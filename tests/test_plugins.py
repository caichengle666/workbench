"""插件内核（wbcore/plugins/host.py）回归测试：扫描/校验/静态检查、启用停用、操作路由、限时、自动停用、存储、设置、定时、重启恢复。

用法：python3 tests/test_plugins.py   （只用标准库；在临时目录里跑，不碰仓库里的 data/）
"""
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
import http.client
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

import app
from wbcore.plugins import host as ph

HERE = str(REPO_ROOT)


def write_plugin(root, pid, manifest, code=None):
    d = os.path.join(root, "plugins", pid)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        f.write(manifest if isinstance(manifest, str) else json.dumps(manifest, ensure_ascii=False))
    if code is not None:
        with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8") as f:
            f.write(code)


def mf(pid, **kw):
    to = kw.pop("cap_timeout", None)
    cap = {"name": pid + ".go", "mode": "read", "desc": "测试"}
    if to is not None:
        cap["timeout"] = to
    m = {"id": pid, "name": pid, "desc": "测试", "version": "1.0.0", "api_version": 2, "provides": [cap]}
    m.update(kw)
    return m


class PluginHostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-plugins-test-")
        root = cls.temp.name
        cls._old_base = ph.BASE
        ph.BASE = root
        fixture_manifest = {
            "id": "fixture", "name": "测试插件", "desc": "仅用于插件内核回归测试",
            "version": "1.0.0", "api_version": 2, "schedule": "0 9 * * *",
            "provides": [
                {"name": "fixture.set", "desc": "设置测试值", "mode": "write", "schema": {"value": {"type": "string"}}},
                {"name": "fixture.get", "desc": "读取测试值", "mode": "read"},
                {"name": "fixture.index", "desc": "测试整数参数", "mode": "read", "schema": {"no": {"type": "integer"}}},
                {"name": "fixture.clear", "desc": "清除测试值", "mode": "write"},
            ],
        }
        fixture_code = '''def handle(ctx, name, args):
    if name == "fixture.set":
        value = str(args.get("value") or "").strip()
        if not value:
            return {"ok": False, "error": "测试值不能为空"}
        ctx.store.set("value", value[:200])
        return {"ok": True, "data": ctx.store.get("value")}
    if name == "fixture.get":
        return {"ok": True, "data": ctx.store.get("value", "")}
    if name == "fixture.index":
        return {"ok": True, "data": args.get("no")}
    if name == "fixture.clear":
        ctx.store.set("value", "")
        return {"ok": True, "data": ""}
    return {"ok": False, "error": "不认识的操作"}

def run(ctx):
    value = ctx.store.get("value", "")
    if value:
        ctx.notify("测试提醒：" + value)
'''
        write_plugin(root, "fixture", fixture_manifest, fixture_code)
        write_plugin(root, "badmf", '{"id": "badmf", "name": ')                      # 坏 JSON
        write_plugin(root, "wrongid", mf("other"))                                     # id 和目录不一致
        write_plugin(root, "banned", mf("banned"), "import subprocess\ndef handle(ctx, name, args):\n    return {}\n")
        write_plugin(root, "toplevel", mf("toplevel"), "print('hi')\ndef handle(ctx, name, args):\n    return {}\n")
        write_plugin(root, "crash", mf("crash"), "def handle(ctx, name, args):\n    raise RuntimeError('boom')\n")
        write_plugin(root, "slow", mf("slow"), "import time\ndef handle(ctx, name, args):\n    time.sleep(3)\n    return {}\n")
        write_plugin(root, "quitter", mf("quitter"), "import sys\ndef handle(ctx, name, args):\n    sys.exit(1)\n")
        write_plugin(root, "nodict", mf("nodict"), "def handle(ctx, name, args):\n    return [1, 2]\n")
        write_plugin(root, "nohandle", mf("nohandle"), "X = 1\n")
        write_plugin(root, "netcheck", mf("netcheck"), "def handle(ctx, name, args):\n    return ctx.http_get('http://127.0.0.1:1/')\n")
        marker = os.path.join(root, "must-not-execute")
        write_plugin(root, "sideeffect", mf("sideeffect"), "open(%r, 'w').write('executed')\n" % marker)
        write_plugin(root, "cfgonly", {"id": "cfgonly", "name": "配置型", "desc": "只有 manifest", "version": "0.1.0", "api_version": 2})
        write_plugin(root, "nomenu", {"id": "nomenu", "name": "不上侧栏", "desc": "x", "version": "1", "api_version": 2, "menu": False})
        write_plugin(root, "menuz", {"id": "menuz", "name": "名字很长的插件名字很长", "desc": "x", "version": "1", "api_version": 2,
                                     "menu": {"title": "<b>短名</b>", "order": 1}})
        write_plugin(root, "badmenu", {"id": "badmenu", "name": "坏菜单", "desc": "x", "version": "1", "api_version": 2,
                                       "menu": {"title": "", "order": "1"}})
        os.makedirs(os.path.join(root, "plugins", ".hidden"))
        cls.sent = []
        cls._old_append = ph.chat_append
        ph.chat_append = lambda conv, sender, text, **kw: cls.sent.append((conv, sender, text))
        ph._REG.clear()
        ph._scanned = False
        ph._started = False
        app.AUTH["is_default"] = False
        cls.token = "plugins-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port

    def allow_test_code(self, *pids):
        """旧测试的入口：2026-11-25 起 plugin.py 走真实子进程，不再需要测试专用加载器，这里只做一次扫描。"""
        self.plugins()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        app._SESSIONS.pop(cls.token, None)
        ph.chat_append = cls._old_append
        ph.BASE = cls._old_base
        ph._REG.clear()
        ph._scanned = False
        cls.temp.cleanup()

    def req(self, method, path, payload=None, auth=True, csrf=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        h = {"Content-Type": "application/json"}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if csrf:
            h["X-WB"] = "1"
        body = json.dumps(payload).encode() if payload is not None else None
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            return r.status, json.loads(raw.decode("utf-8"))
        except Exception:
            return r.status, raw.decode("utf-8", "replace")

    def plugins(self):
        s, d = self.req("GET", "/api/plugin-admin/list")
        self.assertEqual(s, 200)
        return {p["id"]: p for p in d["plugins"]}

    def test_01_scan_and_validation(self):
        ps = self.plugins()
        self.assertNotIn(".hidden", ps)
        self.assertNotIn("example", ps)
        self.assertEqual(ps["fixture"]["status"], "off")
        self.assertEqual(ps["fixture"]["kind"], "代码")
        self.assertEqual(ps["fixture"]["problems"], [])
        self.assertEqual(ps["cfgonly"]["kind"], "配置")
        self.assertEqual(ps["cfgonly"]["problems"], [])
        for bad in ("badmf", "wrongid", "nohandle", "sideeffect"):
            self.assertEqual(ps[bad]["status"], "error", bad)
            self.assertTrue(ps[bad]["problems"], bad)
        for loose in ("banned", "toplevel"):   # 个人自用从宽：AST 命中只是提示，不挡启用
            self.assertEqual(ps[loose]["status"], "off", loose)
            self.assertIn("提示", " ".join(ps[loose]["problems"]))
        self.assertIn("subprocess", " ".join(ph.check_code("import subprocess")))
        self.assertIn("顶层", " ".join(ph.check_code("print('diagnostic only')")))
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "must-not-execute")), "扫描不执行代码")

    def test_02_enable_refuses_bad(self):
        for bad in ("badmf", "nohandle", "sideeffect"):
            s, d = self.req("POST", "/api/plugin-admin/enable", {"id": bad})
            self.assertEqual(s, 400, bad)
            self.assertFalse(d["ok"])
            self.assertTrue(d["msg"])
        self.assertNotIn("badmf", ph._state()["enabled"])
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "must-not-execute")), "启用不在工作台进程里执行代码")
        self.assertNotIn("wbplugin_fixture", __import__("sys").modules)
        s, d = self.req("POST", "/api/plugin-admin/enable", {"id": "nope_x"})
        self.assertEqual(s, 400)
        s, d = self.req("POST", "/api/plugin-admin/enable", {"id": "../etc"})
        self.assertEqual(s, 400)
        bad = mf("synerr")
        write_plugin(ph.BASE, "synerr", bad, "def handle(ctx, name, args)\n    return {}\n")
        s, d = self.req("POST", "/api/plugin-admin/enable", {"id": "synerr"})
        self.assertEqual(s, 400)
        self.assertIn("语法错误", d["msg"])

    def test_03_capabilities_flow(self):
        self.allow_test_code("fixture")
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}})
        self.assertEqual(s, 404, "没启用不能调")
        s, d = self.req("POST", "/api/plugin-admin/enable", {"id": "fixture"})
        self.assertEqual((s, d["ok"]), (200, True))
        self.assertEqual(self.plugins()["fixture"]["status"], "on")
        self.assertIn("fixture", ph._state()["enabled"])
        s, d = self.req("POST", "/api/plugins/fixture/set", {"args": {"value": "alpha"}})
        self.assertEqual((s, d["ok"], d["data"]), (200, True, "alpha"))
        s, d = self.req("POST", "/api/plugins/fixture/set", {"args": {}})
        self.assertEqual(s, 200)
        self.assertFalse(d["ok"], "测试插件自己判空")
        s, d = self.req("POST", "/api/plugins/fixture/index", {"args": {"no": "abc"}})
        self.assertEqual(s, 400, "参数类型由内核挡")
        s, d = self.req("POST", "/api/plugins/fixture/index", {"args": {"no": 1, "junk": "x"}})
        self.assertEqual(s, 400, "schema 里没有的参数由内核挡")
        s, d = self.req("POST", "/api/plugins/fixture/index", {"args": {"no": "1"}})
        self.assertEqual(d["data"], 1)
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}})
        self.assertEqual(d["data"], "alpha")
        s, d = self.req("POST", "/api/plugins/fixture/nope", {"args": {}})
        self.assertEqual(s, 404)
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}}, csrf=False)
        self.assertEqual(s, 403)
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}}, auth=False)
        self.assertEqual(s, 401)
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": "notadict"})
        self.assertEqual(s, 400)
        # 测试插件数据位于 data/plugins/，与代码分开保存。
        self.assertTrue(os.path.isfile(os.path.join(ph.BASE, "data", "plugins", "fixture", "store.json")))
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "plugins", "fixture", "store.json")))

    def test_04_disable_keeps_data(self):
        self.allow_test_code("fixture")
        self.req("POST", "/api/plugin-admin/enable", {"id": "fixture"})
        self.req("POST", "/api/plugins/fixture/set", {"args": {"value": "keep"}})
        s, d = self.req("POST", "/api/plugin-admin/disable", {"id": "fixture"})
        self.assertEqual(s, 200)
        self.assertEqual(self.plugins()["fixture"]["status"], "off")
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}})
        self.assertEqual(s, 404)
        self.req("POST", "/api/plugin-admin/enable", {"id": "fixture"})
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}})
        self.assertEqual(d["data"], "keep")

    def test_05_crash_auto_disable(self):
        self.allow_test_code("crash")
        self.req("POST", "/api/plugin-admin/enable", {"id": "crash"})
        for i in range(ph.FAIL_LIMIT):
            s, d = self.req("POST", "/api/plugins/crash/go", {"args": {}})
            self.assertEqual(s, 500 if i < ph.FAIL_LIMIT else 404)
            self.assertIn("boom", d["msg"])
        p = self.plugins()["crash"]
        self.assertEqual(p["status"], "auto_off")
        self.assertIn("自动停用", p["last_error"])
        self.assertNotIn("crash", ph._state()["enabled"])
        self.assertTrue(any("boom" in x for x in p["log"]))
        s, d = self.req("GET", "/healthz")
        self.assertEqual(s, 200)

    def test_06_timeout_exit_and_bad_return(self):
        self.allow_test_code("slow", "quitter", "nodict")
        old = ph.ACTION_TIMEOUT
        ph.ACTION_TIMEOUT = 1
        try:
            self.req("POST", "/api/plugin-admin/enable", {"id": "slow"})
            t = time.time()
            s, d = self.req("POST", "/api/plugins/slow/go", {"args": {}})
            self.assertEqual(s, 504)
            self.assertIn("秒没返回", d["msg"])
            self.assertLess(time.time() - t, 2.5)
        finally:
            ph.ACTION_TIMEOUT = old
        self.req("POST", "/api/plugin-admin/enable", {"id": "quitter"})
        s, d = self.req("POST", "/api/plugins/quitter/go", {"args": {}})
        self.assertEqual(s, 500, "插件里 sys.exit 不能带走工作台")
        self.req("POST", "/api/plugin-admin/enable", {"id": "nodict"})
        s, d = self.req("POST", "/api/plugins/nodict/go", {"args": {}})
        self.assertEqual(s, 500)
        self.assertIn("dict", d["msg"])
        self.assertEqual(self.req("GET", "/healthz")[0], 200)

    def test_07_http_get_blocks_local(self):
        self.allow_test_code("netcheck")
        self.req("POST", "/api/plugin-admin/enable", {"id": "netcheck"})
        s, d = self.req("POST", "/api/plugins/netcheck/go", {"args": {}})
        self.assertEqual(s, 200)
        self.assertFalse(d["ok"])
        self.assertIn("内网", d["error"])
        ctx = ph.Ctx("netcheck")
        self.assertIn("http", ctx.http_get("file:///etc/passwd")["error"])

    def test_08_settings_secret_not_returned(self):
        write_plugin(ph.BASE, "withset", mf("withset", settings=[{"name": "key", "label": "密钥", "type": "secret"},
                                                                {"name": "n", "type": "number"}]),
                     "def handle(ctx, name, args):\n    return {'ok': True, 'has': bool(ctx.setting('key')), 'n': ctx.setting('n')}\n")
        self.plugins()
        self.allow_test_code("withset")
        s, d = self.req("POST", "/api/plugin-admin/settings", {"id": "withset", "values": {"key": "sk-123456789", "n": "3"}})
        self.assertEqual(s, 200)
        st = {x["name"]: x for x in self.plugins()["withset"]["settings"]}
        self.assertEqual(st["key"]["value"], "")
        self.assertTrue(st["key"]["has"])
        self.assertEqual(st["n"]["value"], 3.0)
        self.req("POST", "/api/plugin-admin/settings", {"id": "withset", "values": {"key": ""}})   # 留空不改
        self.req("POST", "/api/plugin-admin/enable", {"id": "withset"})
        s, d = self.req("POST", "/api/plugins/withset/go", {"args": {}})
        self.assertEqual((d["has"], d["n"]), (True, 3.0))
        s, d = self.req("POST", "/api/plugin-admin/settings", {"id": "withset", "values": {"n": "abc"}})
        self.assertEqual(s, 400)
        s, d = self.req("GET", "/api/plugin-admin/list")
        self.assertNotIn("sk-123456789", json.dumps(d))

    def test_09_schedule_run_and_notify(self):
        self.allow_test_code("fixture")
        self.req("POST", "/api/plugin-admin/enable", {"id": "fixture"})
        self.req("POST", "/api/plugins/fixture/clear", {"args": {}})
        self.req("POST", "/api/plugins/fixture/set", {"args": {"value": "reminder probe"}})
        self.sent.clear()
        s, d = self.req("POST", "/api/plugin-admin/run", {"id": "fixture"})
        self.assertEqual(s, 200)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("reminder probe", self.sent[0][2])
        self.assertTrue(self.plugins()["fixture"]["last_run"])

    def test_10_cron(self):
        t = time.strptime("2026-11-24 09:00", "%Y-%m-%d %H:%M")   # 周二
        self.assertTrue(ph.cron_due("0 9 * * *", t))
        self.assertTrue(ph.cron_due("*/15 8-10 * * 1-5", t))
        self.assertFalse(ph.cron_due("0 9 * * 0,6", t))
        self.assertTrue(ph.cron_due("0 9 24 11 2", t))
        self.assertTrue(ph.cron_due("0 9 24 11 1", t), "DOM 命中时，即使 DOW 不命中也应执行")
        self.assertTrue(ph.cron_due("0 9 25 11 2", t), "DOW 命中时，即使 DOM 不命中也应执行")
        self.assertFalse(ph.cron_due("0 9 25 11 1", t), "两个受限字段都不命中时不执行")
        self.assertTrue(ph.cron_due("0 9 24 11 *", t))
        self.assertFalse(ph.cron_due("0 9 25 11 *", t))
        self.assertTrue(ph.cron_due("0 9 * 11 2", t))
        for bad in ("", "* * * *", "61 * * * *", "a * * * *", "*/0 * * * *", "5-1 * * * *"):
            self.assertIsNone(ph._parse_cron(bad), bad)

    def test_11_restart_restores_enabled(self):
        self.plugins()
        ph._save_state({"enabled": {"fixture": {"at": int(time.time()), "version": "1.0.0"}}})
        ph._REG.clear()
        ph._scanned = False
        ph._started = False
        ph.start()
        self.assertEqual(ph._REG["fixture"]["status"], "on", "重启后恢复已启用的代码插件")
        s, d = self.req("POST", "/api/plugins/fixture/get", {"args": {}})
        self.assertEqual(s, 200)

    def test_12_corrupt_state_file(self):
        with open(ph._state_file(), "w") as f:
            f.write("{broken")
        self.assertEqual(ph._state()["enabled"], {})
        self.assertTrue(any(n.startswith("plugins_state.json.bad-") for n in os.listdir(os.path.join(ph.BASE, "data"))))

    def test_13_page_renders(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/?mode=plugins&_wb_player_frame=1", headers={"Cookie": "wb_sess=" + self.token})
        r = c.getresponse()
        html = r.read().decode("utf-8")
        self.assertEqual(r.status, 200)
        self.assertIn('id="pl-list"', html)
        self.assertIn('href="/?mode=plugins"', html)

    def test_14_store_limits(self):
        st = ph.Ctx("fixture").store
        with self.assertRaises(TypeError):
            st.set("x", object())
        with self.assertRaises(ValueError):
            st.set("big", "x" * (ph.STORE_MAX + 10))
        st.set("k", {"a": [1]})
        v = st.get("k")
        v["a"].append(2)
        self.assertEqual(st.get("k"), {"a": [1]}, "get 给的是副本")

    def page(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", path, headers={"Cookie": "wb_sess=" + self.token})
        r = c.getresponse()
        html = r.read().decode("utf-8")
        c.close()
        self.assertEqual(r.status, 200, path)
        return html

    def test_15_menu_in_sidebar(self):
        """像 OpenWrt：启用后侧栏「插件」下出现它的名字（menu.title 优先、转义），menu:false 不出；停用立即消失；坏 menu 拒绝。"""
        ps = self.plugins()
        self.assertTrue(any("menu.title" in x for x in ps["badmenu"]["problems"]))
        self.assertTrue(any("menu.order" in x for x in ps["badmenu"]["problems"]))
        for pid in ("menuz", "nomenu", "cfgonly"):
            s, d = self.req("POST", "/api/plugin-admin/enable", {"id": pid})
            self.assertTrue(d["ok"], (pid, d))
        home = self.page("/?mode=home&_wb_player_frame=1")
        self.assertNotIn("nav-plg", home, "插件子页不再挂侧栏，改成插件页顶部分段切换")
        html = self.page("/?mode=plugins&_wb_player_frame=1")
        self.assertIn('class="seg-tabs" aria-label="插件页面"', html)
        self.assertIn('<a href="/?mode=plugins" class="on" aria-current="page">全部插件</a>', html)
        self.assertIn("&lt;b&gt;短名&lt;/b&gt;", html)
        self.assertNotIn("<b>短名</b>", html)
        self.assertIn('href="/?mode=plugins&amp;view=cfgonly"', html)
        self.assertNotIn("view=nomenu", html)
        nav = [p["id"] for p in ph.nav_plugins()]
        self.assertEqual(nav[0], "menuz", "order 小的在前")
        self.assertIn("cfgonly", nav)
        one = self.page("/?mode=plugins&view=cfgonly&_wb_player_frame=1")
        self.assertIn('data-only="cfgonly"', one)
        self.assertIn("配置型", one)
        self.assertIn('<a href="/?mode=plugins&amp;view=cfgonly" class="on" aria-current="page">', one)
        self.assertIn('class="nav-a on" href="/?mode=plugins"', one, "侧栏「插件」保持高亮")
        ag = self.page("/?mode=agent&view=connect&_wb_player_frame=1")
        self.assertIn('aria-label="Agent 页面"', ag)
        self.assertIn('<a href="/?mode=agent&amp;view=connect" class="on" aria-current="page">接入', ag)
        self.assertNotIn('class="nav-sub"', ag, "Agent 的三个子项不再挂侧栏")
        self.assertIn('<a href="/?mode=agent" class="on" aria-current="page">聊天</a>', self.page("/?mode=agent&view=bogus&_wb_player_frame=1"))
        bad = self.page("/?mode=plugins&view=%3Cx%3E&_wb_player_frame=1")
        self.assertNotIn("data-only", bad)
        missing = self.page("/?mode=plugins&view=nosuch&_wb_player_frame=1")
        self.assertNotIn("data-only", missing)
        self.req("POST", "/api/plugin-admin/disable", {"id": "cfgonly"})
        self.assertNotIn("view=cfgonly", self.page("/?mode=home&_wb_player_frame=1"))
        for pid in ("menuz", "nomenu"):
            self.req("POST", "/api/plugin-admin/disable", {"id": pid})

    def test_16_nav_never_breaks_page(self):
        old = ph.nav_plugins.__globals__["_lazy_start"]
        ph.nav_plugins.__globals__["_lazy_start"] = lambda: 1 / 0
        try:
            self.assertEqual(ph.nav_plugins(), [])
            self.page("/?mode=home&_wb_player_frame=1")
        finally:
            ph.nav_plugins.__globals__["_lazy_start"] = old

    def test_17_child_process_isolation(self):
        """子进程：拿不到工作台环境变量；死循环被杀；print 进日志；能写自己的数据目录；超时可在 manifest 放宽。"""
        os.environ["WB_PASSWORD"] = "host-secret-should-not-leak"
        self.addCleanup(os.environ.pop, "WB_PASSWORD", None)
        write_plugin(ph.BASE, "probe", mf("probe", cap_timeout=2), """import os, json
def handle(ctx, name, args):
    print("hello from plugin")
    with open("own.txt", "w") as f:
        f.write("x")
    ctx.store.set("n", 5)
    return {"ok": True, "env": os.environ.get("WB_PASSWORD"), "cwd": os.getcwd(), "n": ctx.store.get("n"),
            "keys": ctx.store.keys(), "pid": os.getpid()}
""")
        write_plugin(ph.BASE, "spin", mf("spin", cap_timeout=1), "def handle(ctx, name, args):\n    while True:\n        pass\n")
        write_plugin(ph.BASE, "badto", mf("badto", cap_timeout=99999), "def handle(ctx, name, args):\n    return {}\n")
        ps = self.plugins()
        self.assertEqual(ps["badto"]["status"], "error")
        self.req("POST", "/api/plugin-admin/enable", {"id": "probe"})
        s, d = self.req("POST", "/api/plugins/probe/go", {"args": {}})
        self.assertEqual(s, 200, d)
        self.assertIsNone(d["env"])
        self.assertNotEqual(d["pid"], os.getpid())
        self.assertEqual(os.path.realpath(d["cwd"]), os.path.realpath(os.path.join(ph.BASE, "data", "plugins", "probe")))
        self.assertEqual((d["n"], d["keys"]), (5, ["n"]))
        self.assertTrue(os.path.isfile(os.path.join(ph.BASE, "data", "plugins", "probe", "own.txt")))
        self.assertTrue(any("hello from plugin" in x for x in self.plugins()["probe"]["log"]))
        self.req("POST", "/api/plugin-admin/enable", {"id": "spin"})
        t = time.time()
        s, d = self.req("POST", "/api/plugins/spin/go", {"args": {}})
        self.assertEqual(s, 504)
        self.assertIn("强制结束", d["msg"])
        self.assertLess(time.time() - t, 4)
        self.assertEqual(self.req("GET", "/healthz")[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
