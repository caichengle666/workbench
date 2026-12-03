"""能力注册表（wbcore/plugins/capabilities.py，2026-11-28 第一期）：登记、重名、schema 校验、错误码（404/409/504/508/403）、
插件间写 403 cross_write（2026-12-02 二期，原「write 授权与撤销」）、high 风险确认、只读包（ERP）、审计、并发、
Agent 工具清单来自注册表、接口登录/同源、旧「能力与授权」页已去掉（旧地址跳到系统设置，截图）。

用法：python3 -m unittest -v tests.test_capabilities（浏览器部分要 Playwright + /usr/bin/chromium；截图 /tmp/cap-*.png）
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
import shutil
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

_STATE = tempfile.mkdtemp(prefix="wb-caps-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import todos  # noqa: E402
from wbcore.plugins import capabilities as caps, packs as ext, agent_tools as plugintools  # noqa: E402
from wbcore import agent_confirm  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

FAKE = "captest"
OTHER = "capother"


def _start():
    app.AUTH["is_default"] = False
    token = "caps-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


class _FakePack(object):
    """临时登记一个第一方包（真实 Registrar）。"""

    def __init__(self, pid=FAKE, manifest=None):
        self.pid = pid
        self.manifest = manifest or {"name": "测试包 " + pid}

    def __enter__(self):
        ext.PACKS[self.pid] = {"id": self.pid, "manifest": self.manifest, "module": None, "error": "", "order": 99}
        ext.set_enabled(self.pid, True)
        return ext.Registrar(self.pid)

    def __exit__(self, *a):
        caps.unregister_provider(self.pid)
        ext.PACKS.pop(self.pid, None)
        ext._enabled_cache["map"] = None


def _log():
    try:
        with open(os.path.join(_STATE, "data", "plugin_calls.log"), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


def _clear():
    for f in ("cap_grants.json", "plugin_confirms.json", "todos.json"):
        try:
            os.remove(os.path.join(_STATE, "data", f))
        except FileNotFoundError:
            pass
    try:
        os.remove(todos.TODOS_FILE)
    except FileNotFoundError:
        pass


class RegistryTest(unittest.TestCase):
    def setUp(self):
        _clear()

    def test_register_and_public_listing(self):
        with _FakePack() as r:
            r.capability(FAKE + ".echo", lambda a, c: {"ok": True, "a": a}, desc="回显",
                         schema={"q": {"type": "string", "max": 5, "required": True, "desc": "词"}})
            cap = caps.get(FAKE + ".echo")
            self.assertEqual((cap["provider"], cap["mode"], cap["risk"], cap["timeout"]), (FAKE, "read", "normal", 5.0))
            pub = caps.public(cap)
            self.assertNotIn("handler", pub)
            json.dumps(pub)
            self.assertEqual(caps.call("pack:" + OTHER, FAKE + ".echo", {"q": "hi"})[1]["a"], {"q": "hi"})
        self.assertIsNone(caps.get(FAKE + ".echo"))

    def test_bad_registrations(self):
        with _FakePack() as r:
            for name in ("Bad.Name", "single", "a.b.c.d.e", "x." + "y" * 70, "1x.y", "x..y"):
                with self.assertRaises(ValueError, msg=name):
                    r.capability(name, lambda a, c: {})
            with self.assertRaises(ValueError):
                r.capability(FAKE + ".m", lambda a, c: {}, mode="delete")
            with self.assertRaises(ValueError):
                r.capability(FAKE + ".r", lambda a, c: {}, risk="extreme")
            with self.assertRaises(ValueError):
                r.capability(FAKE + ".s", lambda a, c: {}, schema={"q": {"type": "blob"}})
            with self.assertRaises(ValueError):
                r.capability(FAKE + ".t", lambda a, c: {}, timeout=0)
            with self.assertRaises(ValueError):
                r.capability("data." + FAKE, lambda a, c: {}, mode="write")
            with self.assertRaises(ValueError):
                r.capability(FAKE + ".h", "不是函数")

    def test_ask_registration_requires_allowed_write_and_always_confirms(self):
        with _FakePack() as r:
            for bad in ("foo", "", "SEND"):
                with self.assertRaisesRegex(ValueError, "ask"):
                    r.capability(FAKE + ".bad_ask", lambda a, c: {"ok": True}, mode="write", ask=bad)
            with self.assertRaisesRegex(ValueError, "write"):
                r.capability(FAKE + ".read_ask", lambda a, c: {"ok": True}, ask="send")
            r.capability(FAKE + ".send", lambda a, c: {"ok": True}, mode="write",
                         undo=lambda e, c: {"ok": True}, ask="send")
            self.assertEqual(caps.get(FAKE + ".send")["ask"], "send")
            with mock.patch.object(agent_confirm, "direct_on", return_value=True):
                code, out = caps.call("agent:main", FAKE + ".send", {}, {"conv": "main"})
            self.assertEqual(code, 202, out)
            self.assertTrue(out["pending"])
            self.assertEqual(agent_confirm.decide(out["confirm_id"], "deny")[0], 200)

    def test_duplicate_name_rejected_not_overwritten(self):
        first = lambda a, c: {"ok": True, "who": "first"}   # noqa: E731
        with _FakePack() as r1:
            r1.capability(FAKE + ".dup", first)
            with _FakePack(OTHER) as r2:
                with self.assertRaises(ValueError) as cm:
                    r2.capability(FAKE + ".dup", lambda a, c: {"ok": True, "who": "second"})
                self.assertIn("已被", str(cm.exception))
                self.assertEqual(caps.get(FAKE + ".dup")["provider"], FAKE)
                self.assertEqual(caps.call("core", FAKE + ".dup")[1]["who"], "first")
                with self.assertRaises(ValueError):   # 内核能力也抢不走
                    r2.capability("todos.create", lambda a, c: {})
            self.assertEqual(caps.get("todos.create")["provider"], "core")

    def test_pack_load_failure_rolls_back_capabilities(self):
        mod = type("M", (), {})()

        def register(r):
            r.capability(FAKE + ".a", lambda a, c: {})
            r.capability("todos.create", lambda a, c: {})   # 重名 → 整个包出错
        mod.register = register
        ext.PACKS[FAKE] = {"id": FAKE, "manifest": {}, "module": None, "error": "", "order": 99}
        try:
            with self.assertRaises(ValueError):
                register(ext.Registrar(FAKE))
            caps.unregister_provider(FAKE)   # load_packs 出错时就这么撤
            self.assertIsNone(caps.get(FAKE + ".a"))
            self.assertEqual(caps.get("todos.create")["provider"], "core")
        finally:
            ext.PACKS.pop(FAKE, None)


class SchemaTest(unittest.TestCase):
    S = {"q": {"type": "string", "max": 5, "required": True}, "n": {"type": "integer", "min": 1, "max": 9},
         "f": {"type": "boolean"}, "tags": {"type": ["array", "string"], "max": 3}, "kind": {"type": "string", "enum": ["a", "b"]}}

    def test_validate(self):
        v = caps.validate(caps._check_schema(self.S), {"q": "hi", "n": "3", "f": "true", "tags": ["x"]})
        self.assertEqual(v, {"q": "hi", "n": 3, "f": True, "tags": ["x"]})
        self.assertEqual(caps.validate(caps._check_schema(self.S), {"q": "hi", "tags": "a b"})["tags"], "a b")
        bad = [({}, "必填"), ({"q": "   "}, "必填"), ({"q": 5}, "字符串"), ({"q": "123456"}, "太长"),
               ({"q": "x", "n": "x"}, "整数"), ({"q": "x", "n": 1.5}, "整数"), ({"q": "x", "n": 10}, "不能大于"),
               ({"q": "x", "n": True}, "数字"), ({"q": "x", "f": "yes"}, "true"), ({"q": "x", "tags": [1, 2, 3, 4]}, "最多"),
               ({"q": "x", "kind": "c"}, "只能是"), ({"q": "x", "zzz": 1}, "不认识"), ([], "JSON 对象")]
        for args, msg in bad:
            with self.assertRaises(ValueError, msg=repr(args)) as cm:
                caps.validate(caps._check_schema(self.S), args)
            self.assertIn(msg, str(cm.exception), repr(args))

    def test_call_returns_400_with_error_code(self):
        hits = []
        with _FakePack() as r:
            r.capability(FAKE + ".v", lambda a, c: hits.append(a) or {"ok": True}, schema=self.S)
            code, out = caps.call("core", FAKE + ".v", {"q": "toolongvalue"})
            self.assertEqual((code, out["error"], out["ok"]), (400, "bad_args", False))
            self.assertEqual(caps.call("core", FAKE + ".v", {"q": "ok", "x": 1})[0], 400)
            self.assertEqual(caps.call("core", FAKE + ".v", "not a dict")[0], 400)
            self.assertEqual(caps.call("core", FAKE + ".v", {"q": "ok"})[0], 200)
        self.assertEqual(hits, [{"q": "ok"}])   # 校验不过的不执行


class CallTest(unittest.TestCase):
    def setUp(self):
        _clear()

    def test_no_provider_404(self):
        code, out = caps.call("pack:" + FAKE, "nobody.provides_this", {})
        self.assertEqual((code, out["error"]), (404, "no_provider"))

    def test_disabled_provider_409(self):
        with _FakePack() as r:
            r.capability(FAKE + ".x", lambda a, c: {"ok": True})
            ext.set_enabled(FAKE, False)
            code, out = caps.call("core", FAKE + ".x")
            self.assertEqual((code, out["error"]), (409, "provider_disabled"))
            ext.set_enabled(FAKE, True)
            self.assertEqual(caps.call("core", FAKE + ".x")[0], 200)

    def test_timeout_504(self):
        with _FakePack() as r:
            r.capability(FAKE + ".slow", lambda a, c: time.sleep(1.5) or {"ok": True}, timeout=0.3)
            t0 = time.monotonic()
            code, out = caps.call("core", FAKE + ".slow")
            self.assertEqual((code, out["error"]), (504, "timeout_pending"))
            self.assertLess(time.monotonic() - t0, 1.2)
            self.assertEqual(caps.get("calendar.list")["timeout"], caps.DEFAULT_TIMEOUT)

    def test_nesting_508(self):
        depth = []
        with _FakePack() as r:
            def deep(a, c):
                depth.append(c.depth)
                return c.call(FAKE + ".deep", {})
            r.capability(FAKE + ".deep", deep)
            code, out = caps.call("core", FAKE + ".deep")
            self.assertEqual((code, out["error"]), (508, "too_deep"))
            self.assertEqual(depth, [1, 2, 3])
            # 直接用 capabilities.call（不经 ctx.call）也一样累计层数
            r.capability(FAKE + ".deep2", lambda a, c: caps.call("pack:" + FAKE, FAKE + ".deep2", {}))
            self.assertEqual(caps.call("core", FAKE + ".deep2")[0], 508)

    def test_handler_errors(self):
        with _FakePack() as r:
            r.capability(FAKE + ".boom", lambda a, c: 1 / 0)
            r.capability(FAKE + ".val", lambda a, c: (_ for _ in ()).throw(ValueError("参数不对")))
            r.capability(FAKE + ".tup", lambda a, c: (429, {"ok": False, "msg": "满了"}))
            r.capability(FAKE + ".lst", lambda a, c: [1, 2])
            self.assertEqual(caps.call("core", FAKE + ".boom")[1]["error"], "provider_error")
            self.assertEqual(caps.call("core", FAKE + ".val"), (400, {"ok": False, "error": "bad_args", "msg": "参数不对"}))
            self.assertEqual(caps.call("core", FAKE + ".tup")[0], 429)
            self.assertEqual(caps.call("core", FAKE + ".lst"), (200, {"ok": True, "result": [1, 2]}))
        self.assertEqual(caps.call("bad caller!", "calendar.list")[0], 400)

    def test_write_cross_plugin_forbidden(self):
        """2026-12-02 二期：原 test_write_grant_flow。包 / 插件调别人的 write 一律 403 cross_write，授权文件里有也不认；
        调自己的照常；Agent 调没有撤销钩子的 write 进待确认（202），有钩子的直接做。"""
        undo_ok = lambda e, c: {"ok": True}   # noqa: E731
        with _FakePack() as r:
            r.capability(FAKE + ".put", lambda a, c: {"ok": True, "who": c.who}, mode="write")
            r.capability(FAKE + ".put2", lambda a, c: {"ok": True, "who": c.who}, mode="write", undo=undo_ok)
            r.capability(FAKE + ".get", lambda a, c: {"ok": True, "who": c.who})
            caller = "pack:" + OTHER
            ext.PACKS[OTHER] = {"id": OTHER, "manifest": {"name": "调用方"}, "module": None, "error": "", "order": 99}
            grants = os.path.join(_STATE, "data", "cap_grants.json")
            os.makedirs(os.path.dirname(grants), exist_ok=True)
            old = {"version": 1, "grants": {caller: {FAKE + ".put": 1}, "agent:*": {FAKE + ".put": 1}}}
            with open(grants, "w", encoding="utf-8") as f:
                json.dump(old, f)
            try:
                code, out = caps.call(caller, FAKE + ".put")
                self.assertEqual((code, out["error"]), (403, "cross_write"))      # 旧授权不再读
                self.assertIn("改发事件", out["msg"])
                self.assertIn("调用方", out["msg"])                               # 人话里是调用方的名字
                self.assertEqual(caps.call("plugin:someplugin", FAKE + ".put2")[1]["error"], "cross_write")
                self.assertEqual(caps.call(caller, FAKE + ".get")[0], 200)         # 读不受影响
                self.assertEqual(caps.call("pack:" + FAKE, FAKE + ".put")[0], 200)   # 调自己的照常
                self.assertEqual(caps.call("user", FAKE + ".put")[0], 200)
                code, out = caps.call("agent:main", FAKE + ".put2")                # Agent：能撤销 → 直接做
                self.assertEqual((code, out["who"]), (200, "main"))
                code, out = caps.call("agent:main", FAKE + ".put")                 # Agent：撤销不了 → 进待确认
                self.assertEqual(code, 202, out)
                self.assertTrue(out["pending"])
                with open(grants, encoding="utf-8") as f:
                    self.assertEqual(json.load(f), old)                           # 旧数据不删不改
                self.assertFalse(hasattr(caps, "set_grant") or hasattr(caps, "granted"))
            finally:
                ext.PACKS.pop(OTHER, None)

    def test_kernel_todos_create_cross_write_for_packs(self):
        """原 test_kernel_todos_create_needs_grant_for_packs：包建待办不再能靠授权放行（403 cross_write），Agent 照常。"""
        grants = os.path.join(_STATE, "data", "cap_grants.json")
        os.makedirs(os.path.dirname(grants), exist_ok=True)
        with open(grants, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "grants": {"pack:notes": {"todos.create": 1}}}, f)
        self.assertEqual(caps.call("pack:notes", "todos.create", {"title": "x"})[1]["error"], "cross_write")
        self.assertEqual(caps.call("user", "todos.create", {"title": "内核/用户调"})[0], 403)   # 待办自己只认 Agent / 规则
        code, out = caps.call("agent:main", "todos.create", {"title": "Agent 建的"})
        self.assertEqual(code, 200, out)
        self.assertEqual(todos.todos_load()[0]["created_by"], "agent:main")
        self.assertEqual(len(todos.todos_load()), 1)

    def test_high_risk_confirm(self):
        ran = []
        with _FakePack() as r:
            r.capability(FAKE + ".wipe", lambda a, c: ran.append((a, c.who)) or {"ok": True, "wiped": a.get("n")},
                         mode="write", risk="high", schema={"n": {"type": "integer"}})
            # 没有会话（插件之间）：直接 403
            code, out = caps.call("pack:" + FAKE, FAKE + ".wipe", {"n": 1})
            self.assertEqual((code, out["error"]), (403, "needs_confirm"))
            # Agent：在会话里发确认卡片（复用 plugintools 的确认卡片），202
            code, out = plugintools.call("main", {"capability": FAKE + ".wipe", "params": {"n": 2}, "conv": "main"})
            self.assertEqual(code, 202, out)
            self.assertEqual(ran, [])
            cid = out["confirm_id"]
            self.assertEqual(plugintools.confirm_get("main", cid)[1]["confirm"]["status"], "pending")
            code, ok, msg, done = plugintools.user_confirm_code(cid, "approve")
            self.assertEqual(code, 200)
            self.assertTrue(ok, msg)
            self.assertEqual(ran, [({"n": 2}, "main")])
            c = plugintools.confirm_get("main", cid)[1]["confirm"]
            self.assertEqual((c["status"], c["result"]["wiped"]), ("done", 2))
            self.assertEqual(plugintools.user_confirm_code(cid, "approve")[0], 409)   # 不能确认两次
            # 拒绝
            code, out = plugintools.call("main", {"plugin": FAKE, "action": "wipe", "params": {"n": 3}, "conv": "main"})
            self.assertEqual(code, 202)
            self.assertEqual(plugintools.user_confirm_code(out["confirm_id"], "deny")[0], 200)
            self.assertEqual(len(ran), 1)
            # 等确认期间提供方停用：执行时再查一次，不执行
            code, out = plugintools.call("main", {"capability": FAKE + ".wipe", "params": {"n": 4}, "conv": "main"})
            ext.set_enabled(FAKE, False)
            code, ok, msg, done = plugintools.user_confirm_code(out["confirm_id"], "approve")
            self.assertEqual(code, 200)
            self.assertFalse(ok)
            self.assertEqual(len(ran), 1)

    def test_read_only_pack(self):
        with _FakePack(manifest={"name": "只读包", "read_only": True}) as r:
            r.capability(FAKE + ".peek", lambda a, c: {"ok": True})
            with self.assertRaises(ValueError):
                r.capability(FAKE + ".write", lambda a, c: {"ok": True}, mode="write")
            self.assertIsNone(caps.get(FAKE + ".write"))

    def test_audit_log(self):
        with _FakePack() as r:
            r.capability(FAKE + ".a", lambda a, c: {"ok": True})
            r.capability(FAKE + ".w", lambda a, c: {"ok": True}, mode="write")
            caps.call("pack:notes", FAKE + ".a")
            caps.call("pack:notes", FAKE + ".w")
            caps.call("agent:main", "nobody.here")
        log = _log()
        self.assertRegex(log, r"pack:notes cap %s\.a -> 200 \d+ms" % FAKE)
        self.assertIn("pack:notes cap %s.w -> 403" % FAKE, log)
        self.assertIn("cross_write", log)
        self.assertIn("agent:main cap nobody.here -> 404", log)

    def test_concurrent_calls(self):
        lock, seen = threading.Lock(), []
        with _FakePack() as r:
            def h(a, c):
                time.sleep(0.05)
                with lock:
                    seen.append(a["i"])
                return {"ok": True, "i": a["i"]}
            r.capability(FAKE + ".c", h, schema={"i": {"type": "integer"}})
            res = []
            ts = [threading.Thread(target=lambda i=i: res.append(caps.call("core", FAKE + ".c", {"i": i}))) for i in range(30)]
            t0 = time.monotonic()
            [t.start() for t in ts]
            [t.join(10) for t in ts]
            self.assertLess(time.monotonic() - t0, 1.2)   # 并行，不是排队
        self.assertEqual(sorted(seen), list(range(30)))
        self.assertEqual(sorted(o["i"] for c, o in res if c == 200), list(range(30)))

    def test_data_capabilities_feed_ctx_data(self):
        self.assertEqual(caps.read_data("plugin:x", "work_records"), None)   # 空 = None（和原 ctx.data 一致）
        code, out = plugintools.data("main", "work_records")
        self.assertEqual((code, out["data"]), (200, []))
        with _FakePack() as r:
            r.capability("data." + FAKE, lambda a, c: {"ok": True, "data": {"data": [1, 2]}})
            from wbcore.plugins import host as pluginhost
            self.assertEqual(pluginhost.Ctx("someplugin").data(FAKE), {"data": [1, 2]})
            self.assertEqual(plugintools.data("main", FAKE)[1]["data"], {"data": [1, 2]})
            ext.set_enabled(FAKE, False)
            self.assertIsNone(pluginhost.Ctx("someplugin").data(FAKE))
            self.assertEqual(plugintools.data("main", FAKE)[0], 404)


class AgentToolsTest(unittest.TestCase):
    def test_tool_list_generated_from_registry(self):
        rows = plugintools.tools("main")["tools"]
        names = {r.get("capability") for r in rows if r.get("capability")}
        want = {c["name"] for c in plugintools.agent_caps()}
        self.assertEqual(names, want)
        for n in ("calendar.list", "todos.create", "todos.list", "todos.update", "data.work_records"):
            self.assertIn(n, names)
        self.assertNotIn("calendar.source.todos", names)   # agent=False 的不进清单
        t = next(r for r in rows if r.get("capability") == "todos.create")
        self.assertEqual((t["plugin"], t["action"], t["write"], t["mode"]), ("todos", "create", True, "write"))
        self.assertTrue(t["params"]["title"]["required"])
        with _FakePack() as r:
            r.capability(FAKE + ".new_tool", lambda a, c: {"ok": True, "hi": c.who}, desc="新能力自动成为 Agent 工具")
            rows = plugintools.tools("main")["tools"]
            t = next(x for x in rows if x.get("capability") == FAKE + ".new_tool")
            self.assertEqual((t["plugin"], t["action"], t["allowed"]), (FAKE, "new_tool", True))
            self.assertEqual(plugintools.call("main", {"capability": FAKE + ".new_tool"})[1]["hi"], "main")
            self.assertEqual(plugintools.call("main", {"plugin": FAKE, "action": "new_tool"})[1]["hi"], "main")
            ext.set_enabled(FAKE, False)
            self.assertNotIn(FAKE + ".new_tool", {x.get("capability") for x in plugintools.tools("main")["tools"]})
        self.assertEqual(plugintools.call("main", {"capability": "nobody.here"})[0], 404)

    def test_no_legacy_interfaces(self):
        for name in ("call_tool", "call"):
            self.assertFalse(hasattr(ext, name), name)
        for name in ("tool", "provide", "calendar", "data"):
            self.assertFalse(hasattr(ext.Registrar, name), name)
        self.assertFalse(hasattr(plugintools, "call_readonly"))
        for k in ("tool", "provide", "calendar", "data"):
            self.assertNotIn(k, ext.KINDS)


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _clear()

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        h = dict(headers or {})
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read().decode("utf-8")
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def test_list_requires_login(self):
        st, d = self.req("GET", "/api/capabilities", auth=False)
        self.assertEqual(st, 401)
        self.assertNotIn("capabilities", d)
        self.assertEqual(self.req("GET", "/api/capabilities", xwb=False)[0], 403)
        st, _ = self.req("POST", "/api/capabilities/grants", {"op": "grant", "caller": "pack:notes", "capability": "todos.create"},
                         auth=False)
        self.assertEqual(st, 401)

    def test_list_and_grant_api(self):
        """2026-12-02 二期：列表不再带授权；授权接口安全校验照旧，之后一律 410 + 说明，不写 cap_grants.json。"""
        st, d = self.req("GET", "/api/capabilities")
        self.assertEqual(st, 200)
        names = {c["name"]: c for c in d["capabilities"]}
        self.assertEqual(names["todos.create"]["mode"], "write")
        self.assertEqual(names["calendar.list"]["provider"], "core")
        self.assertNotIn("handler", json.dumps(d))
        self.assertNotIn("callers", d)
        self.assertNotIn("grants", d)
        self.assertNotIn("agent_grant", json.dumps(d))
        self.assertTrue(names["todos.create"]["undoable"])
        self.assertFalse(names["backup.create"]["undoable"])
        self.assertEqual(names["backup.create"]["ask"], "")
        body = {"op": "grant", "caller": "pack:notes", "capability": "todos.create"}
        self.assertEqual(self.req("POST", "/api/capabilities/grants", body, xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/capabilities/grants", body, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/capabilities/grants", body, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        for b in (body, dict(body, op="revoke"), {"op": "x"}, []):
            st, d = self.req("POST", "/api/capabilities/grants", b)
            self.assertEqual((st, d.get("error")), (410, "gone"), b)
            self.assertIn("能力与授权", d["msg"])
        self.assertFalse(os.path.exists(os.path.join(_STATE, "data", "cap_grants.json")))
        self.assertEqual(caps.call("pack:notes", "todos.create", {"title": "x"})[1]["error"], "cross_write")

    def test_static_assets(self):
        for path in ("/static/capabilities.js", "/static/capabilities.css"):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
            conn.request("GET", path + "?v=20261129u", headers={"Cookie": "wb_sess=" + self.token})
            r = conn.getresponse()
            r.read()
            conn.close()
            self.assertEqual(r.status, 404, path)
        st, html = self.req("GET", "/?mode=plugins&_wb_player_frame=1")   # 2026-12-02 二期：入口和分段都去掉了
        self.assertNotIn('id="capEntry"', html)
        self.assertNotIn("view=_caps", html)
        self.assertNotIn("能力与授权", html)
        self.assertNotIn("capabilities.js", html)
        st, html = self.req("GET", "/?mode=plugins&view=_rules&_wb_player_frame=1")
        self.assertNotIn("能力与授权", html)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        conn.request("GET", "/?mode=plugins&view=_caps&_wb_player_frame=1", headers={"Cookie": "wb_sess=" + self.token})
        r = conn.getresponse()
        r.read()
        conn.close()
        self.assertEqual((r.status, r.getheader("Location")), (302, "/?mode=settings&_wb_player_frame=1#acSet"))


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class CapsBrowserTest(HttpTest):
    """原「能力与授权」分段的浏览器用例（2026-12-02 二期页面去掉）：插件页没有这个分段 / 入口，旧地址打开落到系统设置的总开关卡片，
    不溢出。截图 /tmp/caps-ui-<desktop|mobile>-gone.png。"""
    def _run(self, w, h, mobile, name):
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            try:
                ctx = br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                     device_scale_factor=2 if mobile else 1)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                ctx.add_init_script("try{localStorage.setItem('wb_bg_off','1')}catch(e){}")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append("pageerror: %s" % e))
                base = "http://127.0.0.1:%d" % self.server.server_port
                page.goto(base + "/?mode=plugins&_wb_player_frame=1", wait_until="load")
                tabs = page.locator(".seg-tabs a").all_inner_texts()
                self.assertIn("联动", [t.strip() for t in tabs])
                self.assertNotIn("能力与授权", [t.strip() for t in tabs])
                self.assertEqual(page.locator("#capEntry").count(), 0)
                page.goto(base + "/?mode=plugins&view=_caps&_wb_player_frame=1", wait_until="load")
                self.assertIn("mode=settings", page.url)
                page.wait_for_selector("#acSet [role=switch]", timeout=10000)
                self.assertTrue(page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"))
                page.locator("#acSet").scroll_into_view_if_needed()
                page.screenshot(path="/tmp/caps-ui-%s-gone.png" % name)
                self.assertEqual(errors, [])
            finally:
                br.close()

    def test_desktop(self):
        self._run(1280, 900, False, "desktop")

    def test_mobile(self):
        self._run(390, 844, True, "mobile")

    # 浏览器类不重复跑父类的接口用例
    test_list_requires_login = test_list_and_grant_api = test_static_assets = None


if __name__ == "__main__":
    unittest.main()
