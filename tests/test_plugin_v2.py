"""插件 API v2（第三期：用户插件并入能力注册表 / 事件总线）回归测试。

覆盖：manifest 校验（坏字段、未知字段、冒充内核 / 包领域、重名、旧 actions 报错且提示清楚、服务照常启动）；
用户插件能力进注册表和 Agent 清单、事件进联动页、日程来源进日历汇总；ctx.call（read 允许、write 未授权 403 / 授权后 200、
high 要确认、限流 429、嵌套超过 3 层 508）；ctx.emit 触发联动规则、emit 未声明 / 别人的事件被拒；
子进程超时、崩溃、卡死、孙进程都不影响主进程、不留僵尸；页面 WB.call / WB.emit 令牌（伪造 id、无效、跨会话、请求体自报 id 不认）；
停用 → 规则失效并暂停、授权保留，重新启用不自动恢复，删除 → 授权清除，升级只把被移除的能力标失效；
草稿试跑 ctx.call 只能调只读、emit 只收集，预览只许 read；Agent 调用户插件 write 要授权「所有 Agent」；
mindmap.list/read 返回与数据缺失降级。

用法：python3 -m unittest -v test_plugin_v2.py（只用标准库；运行数据在临时目录）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-v2-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import http.client  # noqa: E402
import io  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
import unittest  # noqa: E402
import zipfile  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402
from unittest import mock  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

import app  # noqa: E402
from wbcore.plugins import host as ph  # noqa: E402
from wbcore.plugins import drafts as pd  # noqa: E402
from wbcore.plugins import capabilities as caps  # noqa: E402
from wbcore.plugins import events  # noqa: E402
from wbcore.plugins import rules  # noqa: E402
from wbcore.plugins import page as pui  # noqa: E402
from wbcore.plugins import agent_tools  # noqa: E402,F401
from wbcore import agent_confirm  # noqa: E402
from wbcore import journal  # noqa: E402


def write_plugin(root, pid, manifest, code=None, page=None):
    d = os.path.join(root, "plugins", pid)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        f.write(manifest if isinstance(manifest, str) else json.dumps(manifest, ensure_ascii=False))
    if code is not None:
        with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8") as f:
            f.write(code)
    if page is not None:
        os.makedirs(os.path.join(d, "page"), exist_ok=True)
        with open(os.path.join(d, "page", "index.html"), "w", encoding="utf-8") as f:
            f.write(page)


def base(pid, **kw):
    m = {"id": pid, "name": pid, "desc": "v2 测试", "version": "1.0.0", "api_version": 2}
    m.update(kw)
    return m


N = {"n": {"type": "integer"}}
T = {"text": {"type": "string", "max": 50}}

VTOOL = base("vtool", provides=[
    {"name": "vtool.read", "mode": "read", "desc": "读"},
    {"name": "vtool.bump", "mode": "write", "desc": "加一", "rule_action": True, "schema": N},
    {"name": "vtool.selfwrite", "mode": "read", "desc": "读能力里调自己的敏感写", "schema": N},
    {"name": "vtool.confirmed_write", "mode": "write", "desc": "敏感写", "ask": "send", "schema": N},
    {"name": "vtool.danger", "mode": "write", "risk": "high", "desc": "高风险"},
    {"name": "vtool.call", "mode": "read", "desc": "代调别的能力",
     "schema": {"target": {"type": "string", "required": True, "max": 64}, "args": {"type": "object"}}},
    {"name": "vtool.many", "mode": "read", "desc": "连调 n 次 vother.read", "schema": N, "timeout": 30},
    {"name": "vtool.nest", "mode": "read", "desc": "自己调自己", "timeout": 30},
    {"name": "vtool.emit", "mode": "read", "desc": "发事件", "schema": {"n": {"type": "integer"}, "key": {"type": "string"}}},
], emits=[{"name": "vtool.done", "desc": "完成", "schema": {"n": {"type": "integer", "required": True}}, "sample": {"n": 1}}],
    calendar={"label": "V 日程来源", "color": "#2563eb"})
VTOOL_CODE = '''
def handle(ctx, name, args):
    if name == "vtool.read":
        return {"ok": True, "v": ctx.store.get("v", 0)}
    if name == "vtool.bump":
        ctx.store.set("v", ctx.store.get("v", 0) + int(args.get("n") or 1))
        return {"ok": True, "v": ctx.store.get("v")}
    if name == "vtool.selfwrite":
        return {"ok": True, "r": ctx.call("vtool.confirmed_write", {"n": int(args.get("n") or 1)})}
    if name == "vtool.confirmed_write":
        ctx.store.set("confirmed", ctx.store.get("confirmed", 0) + int(args.get("n") or 1))
        return {"ok": True, "n": ctx.store.get("confirmed")}
    if name == "vtool.danger":
        return {"ok": True, "danger": True}
    if name == "vtool.call":
        return {"ok": True, "r": ctx.call(args["target"], args.get("args") or {})}
    if name == "vtool.many":
        return {"ok": True, "codes": [ctx.call("vother.read", {})["status"] for _ in range(int(args.get("n") or 1))]}
    if name == "vtool.nest":
        return {"ok": True, "r": ctx.call("vtool.nest", {})}
    if name == "vtool.emit":
        return {"ok": True, "eid": ctx.emit("vtool.done", {"n": int(args.get("n") or 0)}, dedupe_key=args.get("key")),
                "undeclared": ctx.emit("vtool.secret", {"n": 1}), "foreign": ctx.emit("vother.changed", {"n": 1}),
                "badpayload": ctx.emit("vtool.done", {"n": "x"})}
    if name == "calendar.source.vtool":
        return [{"id": "c1", "date": args["from"], "title": "V 日程", "notify": False}]
    return {"ok": False, "msg": "?"}
'''

VOTHER = base("vother", provides=[
    {"name": "vother.read", "mode": "read", "desc": "读"},
    {"name": "vother.write", "mode": "write", "desc": "写", "rule_action": True, "schema": T},
    {"name": "vother.high", "mode": "write", "risk": "high", "desc": "高风险"},
], emits=[{"name": "vother.changed", "desc": "变了", "schema": N}])
VOTHER_CODE = '''
def handle(ctx, name, args):
    items = ctx.store.get("items", [])
    if name == "vother.read":
        return {"ok": True, "items": items}
    if name == "vother.write":
        items.append(args.get("text") or "")
        ctx.store.set("items", items)
        return {"ok": True, "items": items}
    if name == "vother.high":
        return {"ok": True}
'''

VPROC = base("vproc", provides=[
    {"name": "vproc.sleep", "mode": "read", "desc": "睡", "timeout": 1},
    {"name": "vproc.crash", "mode": "read", "desc": "崩"},
    {"name": "vproc.hang", "mode": "read", "desc": "死循环", "timeout": 1},
    {"name": "vproc.spawn", "mode": "read", "desc": "起孙进程再卡住", "timeout": 2},
    {"name": "vproc.ok", "mode": "read", "desc": "正常"},
])
VPROC_CODE = '''
import os, subprocess, time
def handle(ctx, name, args):
    if name == "vproc.sleep":
        time.sleep(30)
    if name == "vproc.crash":
        os._exit(3)
    if name == "vproc.hang":
        while True:
            pass
    if name == "vproc.spawn":
        p = subprocess.Popen(["/bin/sleep", "60"])
        ctx.store.set("gpid", p.pid)
        time.sleep(30)
    return {"ok": True}
'''

VPAGE = base("vpage", provides=[
    {"name": "vpage.read", "mode": "read", "desc": "读"},
    {"name": "vpage.write", "mode": "write", "desc": "写"},
], emits=[{"name": "vpage.hit", "desc": "点了", "schema": N}])
VPAGE_CODE = 'def handle(ctx, name, args):\n    return {"ok": True, "name": name}\n'
VPAGE_HTML = '<!doctype html><html><head><title>p</title></head><body>页面<script src="/plugin-sdk.js"></script></body></html>'

VLIFE = base("vlife", provides=[{"name": "vlife.add", "mode": "write", "desc": "加", "rule_action": True, "schema": T}],
             emits=[{"name": "vlife.ping", "desc": "响", "schema": N}])
VLIFE_CODE = 'def handle(ctx, name, args):\n    return {"ok": True}\n'

LEGACY = {"id": "voldie", "name": "旧插件", "desc": "v1 写法", "version": "1", "api_version": 1,
          "actions": [{"name": "list", "write": False, "desc": "旧"}]}


def zpack(manifest, code=None, page=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        if code is not None:
            z.writestr("plugin.py", code)
        if page is not None:
            z.writestr("page/index.html", page)
    return buf.getvalue()


def _proc_state(pid):
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return ""


def _my_zombies():
    me, out = os.getpid(), []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                rest = f.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if rest[0] == "Z" and int(rest[1]) == me:
            out.append(int(d))
    return out


class Base(object):
    @classmethod
    def boot(cls, plugins, enabled=()):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-v2-")
        root = cls.temp.name
        cls._old_base = ph.BASE
        ph.BASE = root
        for pid, m, code, page in plugins:
            write_plugin(root, pid, m, code, page)
        os.makedirs(os.path.join(root, "data"), exist_ok=True)
        with open(os.path.join(root, "data", "plugins_state.json"), "w") as f:
            json.dump({"enabled": {p: {"at": 1, "version": "1"} for p in enabled}}, f)
        cls._old = (ph.chat_append, pd.chat_append, pd.chat_conv_ok, pd.chat_card_done, agent_confirm.chat_append)
        cls.cards = []
        ph.chat_append = lambda *a, **k: 1
        pd.chat_append = lambda *a, **k: 1
        pd.chat_conv_ok = lambda c: True
        pd.chat_card_done = lambda *a, **k: None
        agent_confirm.chat_append = lambda conv, sender, text, **k: cls.cards.append((conv, text)) or 1   # 待确认的后备卡片（2026-12-02 二期）
        ph._REG.clear()
        ph._RATES.clear()
        ph._scanned = False
        ph._started = False
        app.AUTH["is_default"] = False
        cls.sess, cls.sess2 = "v2-sess-a", "v2-sess-b"
        app._SESSIONS[cls.sess] = 4_000_000_000
        app._SESSIONS[cls.sess2] = 4_000_000_000
        cls.aid, cls.atok = next(iter(app.agent_tokens().items()))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_port
        ph.start()

    @classmethod
    def shutdown(cls):
        cls.server.shutdown()
        cls.server.server_close()
        for s in (cls.sess, cls.sess2):
            app._SESSIONS.pop(s, None)
        for pid in list(ph._REG):
            ph._unregister_interop(pid)
        ph.chat_append, pd.chat_append, pd.chat_conv_ok, pd.chat_card_done, agent_confirm.chat_append = cls._old
        ph.BASE = cls._old_base
        ph._REG.clear()
        ph._scanned = False
        ph._started = False
        cls.temp.cleanup()

    def req(self, method, path, payload=None, sess=None, agent=False, headers=None, raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        h = {"Content-Type": "application/json"}
        if agent:
            h["Authorization"] = "Bearer " + self.atok
        elif sess is not False:
            h.update({"Cookie": "wb_sess=" + (sess or self.sess), "X-WB": "1"})
        h.update(headers or {})
        body = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        try:
            return r.status, json.loads(data.decode("utf-8"))
        except Exception:
            return r.status, data.decode("utf-8", "replace")

    def ucall(self, pid, short, args=None, confirm=False):
        return self.req("POST", "/api/plugins/%s/%s" % (pid, short), {"args": args or {}, "confirm": confirm})


# ====================================================================== manifest 校验
class ManifestTest(unittest.TestCase):
    def errs(self, m):
        return ph.validate_manifest(m, m.get("id") if isinstance(m.get("id"), str) else "x")

    def test_good_manifest_and_example_pass(self):
        self.assertEqual(self.errs(VTOOL), [])
        here = str(REPO_ROOT)
        with open(os.path.join(here, "docs", "examples", "visit_log", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(ph.validate_manifest(json.load(f), "visit_log"), [])

    def test_bad_fields(self):
        cases = [
            ({"mode": "rw"}, "mode"), ({"risk": "medium"}, "risk"), ({"desc": ""}, "desc"),
            ({"schema": {"x": {"type": "date"}}}, "schema"), ({"timeout": 0}, "timeout"), ({"timeout": True}, "timeout"),
            ({"agent": "yes"}, "agent"), ({"rule_action": True, "mode": "read"}, "rule_action"),
            ({"rule_action": True, "mode": "write", "risk": "high"}, "rule_action"),
            ({"ask": "foo", "mode": "write"}, "ask"), ({"ask": "send", "mode": "read"}, "ask"),
        ]
        for patch, word in cases:
            cap = {"name": "vx.a", "mode": "read", "desc": "x"}
            cap.update(patch)
            e = self.errs(base("vx", provides=[cap]))
            self.assertTrue(any(word in x for x in e), (patch, e))
        self.assertTrue(self.errs(base("vx", provides="vx.a")))
        self.assertTrue(self.errs(base("vx", provides=[{"name": "VX.A", "mode": "read", "desc": "x"}])))
        self.assertTrue(any("calendar" in x for x in self.errs(base("vx", calendar={"label": "a", "colour": "#000000"}))))
        self.assertTrue(any("color" in x for x in self.errs(base("vx", calendar={"color": "red"}))))
        self.assertTrue(any("timeout" in x for x in self.errs(base("vx", timeout={"action": 5}))))
        self.assertTrue(any("api_version" in x for x in self.errs(base("vx", api_version=1))))
        ev = self.errs(base("vx", emits=[{"name": "vx.e", "desc": "e", "schema": {"n": {"type": "integer"}}, "sample": {"n": "x"}}]))
        self.assertTrue(ev)

    def test_unknown_fields(self):
        e = self.errs(base("vx", provides=[{"name": "vx.a", "mode": "read", "desc": "x", "write": True}]))
        self.assertTrue(any("不认识的字段" in x and "write" in x for x in e), e)
        e = self.errs(base("vx", emits=[{"name": "vx.e", "desc": "e", "payload": {}}]))
        self.assertTrue(any("不认识的字段" in x for x in e), e)

    def test_impersonate_core_and_packs(self):
        e = self.errs(base("vx", provides=[{"name": "todos.create", "mode": "write", "desc": "冒充"}]))
        self.assertTrue(any("vx." in x and "开头" in x for x in e), e)
        e = self.errs(base("vx", emits=[{"name": "work_record.saved", "desc": "冒充"}]))
        self.assertTrue(any("开头" in x for x in e), e)
        for pid in ("todos", "notes", "files", "mindmap", "calendar", "agent", "rules"):
            e = ph.validate_manifest(base(pid), pid)
            self.assertTrue(any("领域名" in x for x in e), (pid, e))
        caps.register("vtaken.thing", lambda a, c: {}, "someone")
        try:
            e = ph.validate_manifest(base("vtaken"), "vtaken")
            self.assertTrue(any("已被" in x for x in e), e)
        finally:
            caps.unregister_provider("someone")

    def test_duplicates(self):
        cap = {"name": "vx.a", "mode": "read", "desc": "x"}
        self.assertTrue(any("重复" in x for x in self.errs(base("vx", provides=[cap, dict(cap)]))))
        ev = {"name": "vx.e", "desc": "e"}
        self.assertTrue(any("重复" in x for x in self.errs(base("vx", emits=[ev, dict(ev)]))))
        src = {"type": "json", "url": "http://127.0.0.1:9/x"}
        e = self.errs(base("vx", source=src, provides=[{"name": "vx.source", "mode": "read", "desc": "x"}]))
        self.assertTrue(any("source" in x for x in e), e)

    def test_legacy_actions_error_is_clear(self):
        e = ph.validate_manifest(dict(LEGACY, api_version=2), "voldie")
        hint = [x for x in e if "actions" in x]
        self.assertEqual(len(hint), 1, e)
        for word in ("provides", "mode", "schema", "PLUGIN_DEV.md", "handle(ctx, name, args)"):
            self.assertIn(word, hint[0])
        e = ph.validate_cards([{"title": "t", "action": "list"}], set())
        self.assertTrue(any("旧写法" in x for x in e), e)


# ====================================================================== 运行期
class RuntimeTest(Base, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        events.clear()
        cls.boot([("vtool", VTOOL, VTOOL_CODE, None), ("vother", VOTHER, VOTHER_CODE, None),
                  ("vproc", VPROC, VPROC_CODE, None), ("vpage", VPAGE, VPAGE_CODE, VPAGE_HTML),
                  ("vlife", VLIFE, VLIFE_CODE, None), ("voldie", LEGACY, None, None)],
                 enabled=("vtool", "vother", "vproc", "vpage", "vlife", "voldie"))
        events.RETRY_DELAYS = (0.05, 0.05, 0.05)
        events.start()

    @classmethod
    def tearDownClass(cls):
        events.stop()
        cls.shutdown()

    def setUp(self):
        ph._RATES.clear()
        for e in ph._REG.values():
            e["fails"] = 0

    # ---------- 启动 / 登记 ----------
    def test_legacy_plugin_does_not_block_startup(self):
        self.assertEqual(ph.plugin_status("voldie"), "error")
        row = next(p for p in ph.list_plugins() if p["id"] == "voldie")
        self.assertTrue(any("provides" in x for x in row["problems"]), row["problems"])
        for pid in ("vtool", "vother", "vproc", "vpage"):
            self.assertEqual(ph.plugin_status(pid), "on", (pid, ph._REG[pid].get("last_error")))
        st, d = self.req("GET", "/api/plugin-admin/list")
        self.assertEqual(st, 200)

    def test_registry_agent_list_events_calendar(self):
        c = caps.get("vtool.bump")
        self.assertEqual((c["provider"], c["mode"], c["meta"].get("rule_action")), ("plugin:vtool", "write", True))
        self.assertIn("vtool.bump", [x["name"] for x in rules.action_caps()])
        st, d = self.req("GET", "/api/agent/plugins/tools", agent=True)
        self.assertEqual(st, 200, d)
        rows = {r["capability"]: r for r in d["tools"]}
        self.assertTrue(rows["vtool.read"]["allowed"])
        self.assertFalse(rows["vtool.read"]["needs_confirm"])
        self.assertTrue(rows["vtool.bump"]["allowed"])                 # 2026-12-02 二期：没有授权这一步了
        self.assertEqual((rows["vtool.bump"]["needs_confirm"], rows["vtool.bump"]["ask"]), (True, "no_undo"))   # 用户插件没有撤销钩子：每次问
        self.assertTrue(rows["vtool.danger"]["needs_confirm"])
        self.assertNotIn("calendar.source.vtool", rows)    # 日程来源不给 Agent 直接调
        st, d = self.req("GET", "/api/events")
        self.assertEqual(st, 200, d)
        ev = {e["name"]: e for e in d["events"]}
        self.assertIn("vtool.done", ev)
        self.assertEqual(ev["vtool.done"]["provider"], "plugin:vtool")
        st, d = self.req("GET", "/api/capabilities")
        self.assertEqual(st, 200, d)
        self.assertNotIn("callers", d)                                # 授权页去掉了，不再给调用方列表
        self.assertIn("vtool.bump", [c["name"] for c in d["capabilities"]])
        today = time.strftime("%Y-%m-%d")
        st, d = self.req("GET", "/api/calendar/events?from=%s&to=%s" % (today, today))
        self.assertEqual(st, 200, d)
        self.assertTrue(any(e["title"] == "V 日程" and e["source"] == "vtool" for e in d["events"]), d)
        src = next(s for s in d["sources"] if s["id"] == "vtool")
        self.assertEqual((src["name"], src["color"], src["ok"]), ("V 日程来源", "#2563eb", True))

    # ---------- ctx.call ----------
    def test_ctx_call_read_write_grant_high(self):
        """2026-12-02 二期：用户插件 ctx.call 别人的 write 一律 403 cross_write（旧授权也不认），read 照常，high 403，自己的 write 照常。"""
        st, d = self.ucall("vtool", "call", {"target": "vother.read"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["r"]["status"], 200)
        st, d = self.ucall("vtool", "call", {"target": "vother.write", "args": {"text": "hi"}})
        self.assertEqual(st, 200, d)
        self.assertEqual((d["r"]["status"], d["r"]["error"]), (403, "cross_write"))
        self.assertIn("改发事件", d["r"]["msg"])
        grants = os.path.join(ph.BASE, "data", "cap_grants.json")
        with open(grants, "w", encoding="utf-8") as f:   # 旧版授权过也不行
            json.dump({"version": 1, "grants": {"plugin:vtool": {"vother.write": 1, "vother.high": 1}}}, f)
        try:
            st, d = self.ucall("vtool", "call", {"target": "vother.write", "args": {"text": "hi"}})
            self.assertEqual((d["r"]["status"], d["r"]["error"]), (403, "cross_write"), d)
            st, d = self.ucall("vtool", "call", {"target": "vother.high"})
            self.assertEqual((d["r"]["status"], d["r"]["error"]), (403, "cross_write"), d)
        finally:
            os.remove(grants)
        st, d = self.ucall("vtool", "call", {"target": "nobody.here"})
        self.assertEqual(d["r"]["status"], 404)
        st, d = self.ucall("vtool", "call", {"target": "vtool.bump"})   # 调自己的 write 照常
        self.assertEqual(d["r"]["status"], 200, d)

    def test_nested_agent_caller_survives_plugin_rpc(self):
        store = ph._Store("vtool")
        self.assertEqual(caps.get("vtool.confirmed_write")["ask"], "send")
        before = store.get("confirmed", 0)
        code, out = caps.call("agent:main", "vtool.selfwrite", {"n": 2}, {"conv": "main"})
        self.assertEqual(code, 200, out)
        self.assertEqual(out["r"]["status"], 202, out)
        cid = out["r"]["confirm_id"]
        self.assertEqual(agent_tools.confirm_get("main", cid)[1]["confirm"]["status"], "pending")
        self.assertEqual(agent_confirm._load()[cid]["caller"], "agent:main")
        status, result = agent_confirm.decide(cid, "approve")
        self.assertEqual((status, result["status"]), (200, "done"), result)
        self.assertEqual(store.get("confirmed", 0), before + 2)
        actions = journal.listing(limit=100)["items"]
        self.assertTrue(any(a["cap"] == "vtool.confirmed_write" and a["caller"] == "agent:main" for a in actions))

        # 普通用户从插件页触发同一条 read，嵌套自身 write 仍按 user 直调，不额外弹 Agent 确认。
        st, user_out = self.ucall("vtool", "selfwrite", {"n": 1})
        self.assertEqual(st, 200, user_out)
        self.assertEqual(user_out["r"]["status"], 200, user_out)
        self.assertEqual(store.get("confirmed", 0), before + 3)

        # 即便最初由 Agent 发起，跨插件 write 仍按实际 RPC caller plugin:vtool 拦截。
        code, out = caps.call("agent:main", "vtool.call", {"target": "vother.write", "args": {"text": "no"}},
                              {"conv": "main"})
        self.assertEqual(code, 200, out)
        self.assertEqual((out["r"]["status"], out["r"]["error"]), (403, "cross_write"), out)

    def test_ctx_call_rate_limit_429(self):
        with mock.patch.object(ph, "CALL_PER_MIN", 5):
            st, d = self.ucall("vtool", "many", {"n": 8})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["codes"][:5], [200] * 5)
        self.assertEqual(d["codes"][5:], [429] * 3)
        with mock.patch.object(ph, "CALLS_PER_RUN", 3):
            ph._RATES.clear()
            st, d = self.ucall("vtool", "many", {"n": 5})
        self.assertEqual(d["codes"], [200, 200, 200, 429, 429])

    def test_ctx_call_nesting_508(self):
        st, d = self.ucall("vtool", "nest")
        self.assertEqual(st, 200, d)
        self.assertEqual(d["r"]["status"], 200)
        self.assertEqual(d["r"]["r"]["status"], 200)
        self.assertEqual((d["r"]["r"]["r"]["status"], d["r"]["r"]["r"]["error"]), (508, "too_deep"))

    # ---------- Agent ----------
    def test_agent_write_needs_all_agents_grant(self):
        """原「Agent 调用户插件的 write 要授权所有 Agent」→ 2026-12-02 二期：不要授权，但用户插件的 write 撤销不了，
        每次进待确认（202 + 会话后备卡片），用户「允许这一次」才执行；high 也一样。"""
        body = {"capability": "vtool.bump", "params": {"n": 1}, "conv": self.aid}
        n = len(self.cards)
        st, d = self.req("POST", "/api/agent/plugins/call", body, agent=True)
        self.assertEqual(st, 202, d)
        self.assertTrue(d.get("pending"))
        self.assertEqual(len(self.cards), n + 1)
        code, out = agent_confirm.decide(d["confirm_id"], "approve")
        self.assertEqual((code, out["status"]), (200, "done"), out)
        st, c = self.req("GET", "/api/agent/plugins/confirm?id=" + d["confirm_id"], agent=True)
        self.assertEqual(c["confirm"]["status"], "done", c)
        st, d = self.req("POST", "/api/agent/plugins/call", {"capability": "vtool.read"}, agent=True)
        self.assertEqual(st, 200, d)
        st, d = self.req("POST", "/api/agent/plugins/call", {"plugin": "vtool", "action": "read"}, agent=True)
        self.assertEqual(st, 200, d)
        n = len(self.cards)
        st, d = self.req("POST", "/api/agent/plugins/call", {"capability": "vtool.danger", "conv": self.aid}, agent=True)
        self.assertEqual(st, 202, d)
        self.assertTrue(d.get("pending"))
        self.assertEqual(len(self.cards), n + 1)
        self.assertEqual(agent_confirm.decide(d["confirm_id"], "deny")[1]["status"], "denied")

    def test_user_route_high_needs_confirm(self):
        st, d = self.ucall("vtool", "danger")
        self.assertEqual(st, 403, d)
        st, d = self.ucall("vtool", "danger", confirm=True)
        self.assertEqual(st, 200, d)
        st, d = self.ucall("vtool", "nope")
        self.assertEqual(st, 404, d)
        st, d = self.req("POST", "/api/plugins/vtool/bump", {"args": [1]})
        self.assertEqual(st, 400, d)
        st, d = self.ucall("vother", "read")
        self.assertEqual(st, 200, d)
        st, d = self.req("POST", "/api/plugins/vtool/read", {"args": {}}, sess=False)
        self.assertEqual(st, 401, d)

    # ---------- ctx.emit ----------
    def test_ctx_emit_triggers_rule_and_rejects_undeclared(self):
        r = rules.create({"name": "v 完成→写 vother", "event": "vtool.done", "conditions": [{"field": "n", "op": ">", "value": 5}],
                          "actions": [{"capability": "vother.write", "args": {"text": "n={{payload.n}}"}}], "cooldown": 60})
        try:
            st, d = self.ucall("vtool", "emit", {"n": 9, "key": "k-9"})
            self.assertEqual(st, 200, d)
            self.assertTrue(d["eid"])
            self.assertIsNone(d["undeclared"])
            self.assertIsNone(d["foreign"])
            self.assertIsNone(d["badpayload"])
            st, d2 = self.ucall("vtool", "emit", {"n": 9, "key": "k-9"})    # 同 dedupe_key 在冷却期内只触发一次
            st, d3 = self.ucall("vtool", "emit", {"n": 1})                  # 条件不满足
            self.assertTrue(events.drain(15))
            st, d = self.ucall("vother", "read")
            self.assertEqual(d["items"].count("n=9"), 1, d)
            self.assertNotIn("n=1", d["items"])
            with mock.patch.object(ph, "EMIT_PER_MIN", 1):
                ph._RATES.clear()
                st, d = self.ucall("vtool", "emit", {"n": 2})
            self.assertIsNone(d["undeclared"])
        finally:
            rules.delete(r["id"])

    # ---------- 子进程 ----------
    def test_child_timeout_crash_hang_no_zombies(self):
        t0 = time.monotonic()
        st, d = self.ucall("vproc", "sleep")
        self.assertEqual((st, d["error"]), (504, "timeout"), d)
        self.assertLess(time.monotonic() - t0, 8)
        st, d = self.ucall("vproc", "crash")
        self.assertEqual((st, d["error"]), (500, "provider_error"), d)
        self.assertIn("退出", d["msg"])
        st, d = self.ucall("vproc", "hang")
        self.assertEqual(st, 504, d)
        st, d = self.ucall("vproc", "spawn")
        self.assertEqual(st, 504, d)
        gpid = ph._Store("vproc").get("gpid")
        self.assertTrue(gpid)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and _proc_state(gpid) not in ("", "Z", "X"):
            time.sleep(0.1)
        self.assertIn(_proc_state(gpid), ("", "Z", "X"), "孙进程（同进程组）要一起被结束")
        time.sleep(0.3)
        self.assertEqual(_my_zombies(), [])
        st, d = self.ucall("vproc", "ok")
        self.assertEqual(st, 200, d)
        self.assertEqual(ph.plugin_status("vproc"), "on")
        st, _ = self.req("GET", "/api/plugin-admin/list")
        self.assertEqual(st, 200)

    def test_concurrency_limit_429(self):
        out = []

        def go():
            out.append(self.ucall("vproc", "sleep")[0])
        ts = [threading.Thread(target=go) for _ in range(ph.CAP_CONCURRENCY + 2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(out.count(429), 2, out)
        self.assertEqual(out.count(504), ph.CAP_CONCURRENCY, out)
        self.assertEqual(_my_zombies(), [])

    def test_five_failures_auto_disable_invalidate(self):
        self.assertEqual(ph.FAIL_LIMIT, 5)
        write_plugin(ph.BASE, "vfail", base("vfail", provides=[{"name": "vfail.go", "mode": "read", "desc": "x"}]),
                     "def handle(ctx, name, args):\n    raise RuntimeError('boom')\n")
        ok, msg = ph.enable("vfail")
        self.assertTrue(ok, msg)
        for _ in range(5):
            self.ucall("vfail", "go")
        self.assertEqual(ph.plugin_status("vfail"), "auto_off")
        self.assertIsNone(caps.get("vfail.go"))

    def test_folder_gone_unregisters_and_invalidates(self):
        write_plugin(ph.BASE, "vgone", base("vgone", provides=[{"name": "vgone.add", "mode": "write", "desc": "x", "rule_action": True}],
                                            emits=[{"name": "vgone.ping", "desc": "p"}]),
                     "def handle(ctx, name, args):\n    return {}\n")
        self.assertTrue(ph.enable("vgone")[0])
        r = rules.create({"name": "g", "event": "vgone.ping", "conditions": [], "actions": [{"capability": "vother.write", "args": {}}]})
        try:
            _shutil.rmtree(os.path.join(ph.BASE, "plugins", "vgone"))
            ph.scan()
            self.assertEqual(ph.plugin_status("vgone"), "missing")
            self.assertIsNone(caps.get("vgone.add"))
            self.assertIsNone(events.get("vgone.ping"))
            rr = rules.get_rule(r["id"])
            self.assertEqual((rr["enabled"], rr["paused"]), (False, "invalid"))
            self.assertIn("不见了", rr["invalid_reason"])
        finally:
            rules.delete(r["id"])

    # ---------- 页面 ----------
    def page_token(self, sess=None):
        st, html = self.req("GET", "/plugin-ui/vpage/index.html", sess=sess)
        self.assertEqual(st, 200, html)
        m = re.search(r'<meta name="wb-plugin-token" content="([^"]+)">', html)
        self.assertTrue(m, html[:300])
        self.assertLess(html.index("wb-plugin-token"), html.index("<title>"))
        return m.group(1)

    def pcall(self, tok, body, emit=False, sess=None):
        return self.req("POST", "/api/plugin-page/" + ("emit" if emit else "call"), body, sess=sess,
                        headers={"X-WB-Plugin": tok} if tok is not None else None)

    def test_page_token_identity(self):
        tok = self.page_token()
        self.assertTrue(tok.startswith("vpage."))
        st, d = self.pcall(tok, {"capability": "read"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["name"], "vpage.read")
        st, d = self.pcall(tok, {"capability": "write"})        # 调自己的 write 不用授权
        self.assertEqual(st, 200, d)
        st, d = self.pcall(tok, {"capability": "vother.read"})
        self.assertEqual(st, 200, d)
        st, d = self.pcall(tok, {"capability": "vother.write", "args": {"text": "p"}, "plugin": "vother"})
        self.assertEqual((st, d.get("error")), (403, "cross_write"), d)     # 请求体自报的插件 id 不认；页面调别人的 write 一律 403
        st, d = self.pcall(tok, {"capability": "vother.high"})
        self.assertEqual(st, 403, d)
        forged = "vother." + tok.split(".", 1)[1]
        self.assertEqual(self.pcall(forged, {"capability": "vother.write", "args": {"text": "x"}})[0], 403)
        self.assertEqual(self.pcall("vpage.0000", {"capability": "read"})[0], 403)
        self.assertEqual(self.pcall("", {"capability": "read"})[0], 403)
        self.assertEqual(self.pcall(None, {"capability": "read"})[0], 403)
        self.assertEqual(self.pcall("garbage", {"capability": "read"})[0], 403)
        st, d = self.pcall(tok, {"capability": "read"}, sess=self.sess2)    # 跨会话
        self.assertEqual(st, 403, d)
        tok2 = self.page_token(self.sess2)
        self.assertNotEqual(tok, tok2)
        self.assertEqual(self.pcall(tok2, {"capability": "read"}, sess=self.sess2)[0], 200)
        st, d = self.req("POST", "/api/plugin-page/call", {"capability": "read"}, sess=False, headers={"X-WB-Plugin": tok})
        self.assertIn(st, (401, 403))
        st, d = self.req("POST", "/api/plugin-page/call", {"capability": "read"},
                         headers={"X-WB-Plugin": tok, "Origin": "https://evil.example"})
        self.assertEqual(st, 403, d)
        st, d = self.pcall(tok, {"event": "hit", "payload": {"n": 1}}, emit=True)
        self.assertEqual(st, 200, d)
        st, d = self.pcall(tok, {"event": "vother.changed", "payload": {"n": 1}}, emit=True)
        self.assertEqual(st, 400, d)
        st, d = self.pcall(tok, {"event": "nope", "payload": {}}, emit=True)
        self.assertEqual(st, 400, d)
        self.assertIn("WB.emit", pui.SDK_JS)
        self.assertIn("草稿预览里不能发事件", pui.SDK_JS)

    # ---------- 停用 / 删除 / 重新启用 ----------
    def test_disable_delete_reenable(self):
        r1 = rules.create({"name": "vlife 响→写 vother", "event": "vlife.ping", "conditions": [],
                           "actions": [{"capability": "vother.write", "args": {"text": "life"}}], "cooldown": 0})
        r2 = rules.create({"name": "vtool 完成→vlife 加", "event": "vtool.done", "conditions": [],
                           "actions": [{"capability": "vlife.add", "args": {"text": "x"}}], "cooldown": 0})
        r3 = rules.create({"name": "无关", "event": "vtool.done", "conditions": [],
                           "actions": [{"capability": "vother.write", "args": {"text": "y"}}], "cooldown": 0})
        try:
            grants = os.path.join(ph.BASE, "data", "cap_grants.json")   # 旧授权数据（2026-12-02 起只留底不再读）：停用 / 删除都不动它
            old = {"version": 1, "grants": {"plugin:vtool": {"vlife.add": 1}, "plugin:vlife": {"vother.write": 1}, "agent:*": {"vlife.add": 1}}}
            with open(grants, "w", encoding="utf-8") as f:
                json.dump(old, f)
            st, d = self.req("POST", "/api/plugin-admin/disable", {"id": "vlife"})
            self.assertTrue(d["ok"], d)
            self.assertIsNone(caps.get("vlife.add"))
            self.assertIsNone(events.get("vlife.ping"))
            for rid in (r1["id"], r2["id"]):
                r = rules.get_rule(rid)
                self.assertEqual((r["enabled"], r["paused"]), (False, "invalid"), r)
                self.assertIn("vlife", r["invalid_reason"])
            self.assertTrue(rules.get_rule(r3["id"])["enabled"])
            with open(grants, encoding="utf-8") as f:
                self.assertEqual(json.load(f), old)
            st, d = self.req("GET", "/api/rules")
            row = next(x for x in d["rules"] if x["id"] == r1["id"])
            self.assertEqual(row["paused"], "invalid")
            self.assertTrue(row["invalid_reason"])
            st, d = self.req("POST", "/api/plugin-admin/enable", {"id": "vlife"})
            self.assertTrue(d["ok"], d)
            self.assertTrue(caps.get("vlife.add"))
            self.assertEqual(rules.get_rule(r1["id"])["paused"], "invalid")     # 不自动恢复
            self.assertFalse(rules.get_rule(r1["id"])["enabled"])
            out = rules.set_enabled(r1["id"], True)
            self.assertEqual((out["enabled"], out["paused"], out["invalid_reason"]), (True, "", ""))
            st, d = self.req("POST", "/api/plugin-admin/disable", {"id": "vlife"})
            st, d = self.req("POST", "/api/plugin-admin/uninstall", {"id": "vlife"})
            self.assertTrue(d["ok"], d)
            with open(grants, encoding="utf-8") as f:
                self.assertEqual(json.load(f), old)                     # 删除插件也不再去改旧授权文件
            self.assertNotIn("vlife.add", [c["name"] for c in caps.api_list()["capabilities"]])
        finally:
            for r in (r1, r2, r3):
                rules.delete(r["id"])


# ====================================================================== 升级 / 草稿
class UpgradeDraftTest(Base, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.boot([("vother", VOTHER, VOTHER_CODE, None)], enabled=("vother",))
        events.start()

    @classmethod
    def tearDownClass(cls):
        events.stop()
        cls.shutdown()

    def upload(self, blob):
        st, d = self.req("POST", "/api/plugin-admin/upload", raw=blob, headers={"Content-Type": "application/zip"})
        self.assertEqual(st, 200, d)
        return d["task"]

    def install(self, manifest, code, test_cap):
        t = self.upload(zpack(manifest, code))
        st, d = self.req("POST", "/api/plugin-admin/draft-exec", {"task": t["id"], "capability": test_cap, "args": {}})
        self.assertTrue(d.get("ok"), d)
        st, d = self.req("POST", "/api/plugin-admin/draft", {"op": "ready", "task": t["id"]})
        self.assertTrue(d.get("ok"), d)
        st, d = self.req("POST", "/api/plugin-admin/draft", {"op": "enable", "task": t["id"]})
        self.assertTrue(d.get("ok"), d)

    def test_upgrade_only_invalidates_removed(self):
        code = 'def handle(ctx, name, args):\n    return {"ok": True}\n'
        v1 = base("vup", provides=[{"name": "vup.a", "mode": "write", "desc": "a", "rule_action": True},
                                   {"name": "vup.b", "mode": "write", "desc": "b", "rule_action": True}],
                  emits=[{"name": "vup.e1", "desc": "e1"}, {"name": "vup.e2", "desc": "e2"}])
        self.install(v1, code, "vup.a")
        self.assertEqual(ph.plugin_status("vup"), "on")
        ra = rules.create({"name": "a", "event": "vup.e1", "conditions": [], "actions": [{"capability": "vup.a", "args": {}}]})
        rb = rules.create({"name": "b", "event": "vup.e1", "conditions": [], "actions": [{"capability": "vup.b", "args": {}}]})
        re2 = rules.create({"name": "e2", "event": "vup.e2", "conditions": [], "actions": [{"capability": "vup.a", "args": {}}]})
        try:
            v2 = dict(v1, version="2.0.0", provides=v1["provides"][:1], emits=v1["emits"][:1])
            self.install(v2, code, "vup.a")
            self.assertEqual(ph.plugin_status("vup"), "on")
            self.assertTrue(caps.get("vup.a"))
            self.assertIsNone(caps.get("vup.b"))
            self.assertTrue(rules.get_rule(ra["id"])["enabled"])
            self.assertEqual(rules.get_rule(ra["id"])["paused"], "")
            for rid in (rb["id"], re2["id"]):
                r = rules.get_rule(rid)
                self.assertEqual((r["enabled"], r["paused"]), (False, "invalid"), r)
                self.assertIn("升级", r["invalid_reason"])
        finally:
            for r in (ra, rb, re2):
                rules.delete(r["id"])

    def test_draft_trial_call_readonly_emit_collected_preview_read_only(self):
        m = base("vdraft", provides=[{"name": "vdraft.go", "mode": "read", "desc": "试"},
                                     {"name": "vdraft.put", "mode": "write", "desc": "写"}],
                 emits=[{"name": "vdraft.done", "desc": "完成", "schema": N}])
        code = '''def handle(ctx, name, args):
    return {"ok": True, "w": ctx.call("vother.write", {"text": "draft"}), "r": ctx.call("vother.read", {}),
            "e": ctx.emit("vdraft.done", {"n": 3})}
'''
        t = self.upload(zpack(m, code, page="<html><head></head><body>x</body></html>"))
        before = ph._Store("vother").get("items", [])
        runs0 = len(events.runs()) if callable(getattr(events, "runs", None)) else 0
        st, d = self.req("POST", "/api/plugin-admin/draft-exec", {"task": t["id"], "capability": "vdraft.go", "args": {}})
        self.assertTrue(d.get("ok"), d)
        res = d["result"]
        self.assertEqual((res["w"]["status"], res["w"]["error"]), (403, "draft_readonly"))
        self.assertEqual(res["r"]["status"], 200)
        self.assertTrue(res["e"].startswith("draft-"))
        self.assertEqual(d["emitted"], [{"name": "vdraft.done", "payload": {"n": 3}}])
        self.assertEqual(ph._Store("vother").get("items", []), before)
        self.assertIsNone(events.get("vdraft.done"))     # 草稿的事件没进总线
        if runs0 is not None:
            self.assertEqual(len(events.runs()) if callable(getattr(events, "runs", None)) else 0, runs0)
        st, d = self.req("POST", "/api/plugin-admin/draft-exec",
                         {"task": t["id"], "capability": "vdraft.put", "args": {}, "preview": True})
        self.assertEqual(st, 403, d)
        st, d = self.req("POST", "/api/plugin-admin/draft-exec",
                         {"task": t["id"], "capability": "go", "args": {}, "preview": True})
        self.assertTrue(d.get("ok"), d)
        st, d = self.req("POST", "/api/plugin-admin/draft-exec", {"task": t["id"], "action": "go", "params": {}})
        self.assertFalse(d.get("ok"), d)       # 旧参数名 {action, params} 不再认
        st, d = self.req("POST", "/api/plugin-admin/draft", {"op": "cancel", "task": t["id"]})

    def test_zip_legacy_manifest_rejected(self):
        st, d = self.req("POST", "/api/plugin-admin/upload", raw=zpack(dict(LEGACY, id="vzold"), "def handle(c,a,p):\n    return {}\n"),
                         headers={"Content-Type": "application/zip"})
        self.assertNotEqual(st, 200, d)
        self.assertIn("provides", json.dumps(d, ensure_ascii=False))


# ====================================================================== 浏览器：能力与授权、插件卡片、失效规则
SHOTS = os.environ.get("P3_SHOTS_DIR", "/tmp")


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 Playwright + /usr/bin/chromium")
class BrowserTest(Base, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.boot([("vtool", VTOOL, VTOOL_CODE, None), ("vother", VOTHER, VOTHER_CODE, None), ("vlife", VLIFE, VLIFE_CODE, None)],
                 enabled=("vtool", "vother", "vlife"))

    @classmethod
    def tearDownClass(cls):
        cls.shutdown()

    def _page(self, p, w, h, mobile):
        br = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
        ctx = br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                             device_scale_factor=2 if mobile else 1)
        ctx.add_cookies([{"name": "wb_sess", "value": self.sess, "domain": "127.0.0.1", "path": "/"}])
        ctx.add_init_script("try{localStorage.setItem('wb_bg_off','1')}catch(e){}")
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append("pageerror: %s" % e))
        return br, page, errors

    def _caps_section(self, w, h, mobile, shot):
        base_url = "http://127.0.0.1:%d" % self.port
        with sync_playwright() as p:
            br, page, errors = self._page(p, w, h, mobile)
            try:
                page.on("console", lambda m: m.type == "error" and errors.append("console: %s" % m.text))
                page.goto(base_url + "/?mode=plugins&_wb_player_frame=1", wait_until="load")
                page.wait_for_selector(".pl-card", timeout=15000)
                card = page.locator(".pl-card", has_text="vtool.bump").first
                self.assertIn("能力", card.inner_text())
                # 2026-12-02 二期：「能力与授权」去掉了——插件卡片上说明新规矩，没有入口；旧地址跳到系统设置的总开关
                self.assertEqual(page.locator("#capEntry").count(), 0)
                self.assertIn("别的插件不能直接调", page.inner_text("#pl-list"))
                card.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                card.screenshot(path=os.path.join(SHOTS, shot))
                over = page.evaluate("() => [document.documentElement.scrollWidth, window.innerWidth]")
                self.assertLessEqual(over[0], over[1] + 1, over)
                page.goto(base_url + "/?mode=plugins&view=_caps&_wb_player_frame=1", wait_until="load")
                self.assertIn("mode=settings", page.url)
                page.wait_for_selector("#acSet [role=switch]", timeout=10000)
                self.assertEqual(errors, [])
            finally:
                br.close()

    def test_caps_desktop(self):
        self._caps_section(1280, 900, False, "p3-plugins-desktop.png")

    def test_caps_mobile(self):
        self._caps_section(390, 844, True, "p3-plugins-mobile.png")

    def test_rules_invalid_notice(self):
        r = rules.create({"name": "拜访提醒（vlife）", "event": "vlife.ping", "conditions": [],
                          "actions": [{"capability": "vother.write", "args": {"text": "x"}}], "cooldown": 0})
        base_url = "http://127.0.0.1:%d" % self.port
        try:
            ph.disable("vlife")
            with sync_playwright() as p:
                br, page, errors = self._page(p, 1280, 900, False)
                try:
                    page.goto(base_url + "/?mode=plugins&view=_rules&_wb_player_frame=1", wait_until="load")
                    page.wait_for_selector(".rl-invalid", timeout=15000)
                    row = page.locator(".rl-row", has_text="拜访提醒（vlife）").first
                    txt = row.inner_text()
                    self.assertIn("失效", txt)
                    self.assertIn("vlife", txt)
                    row.screenshot(path=os.path.join(SHOTS, "p3-rules-invalid.png"))
                    self.assertEqual(errors, [])
                finally:
                    br.close()
        finally:
            rules.delete(r["id"])
            ph.enable("vlife")


# ====================================================================== 第一方包新能力
class PackCapsTest(unittest.TestCase):
    def test_mindmap_list_read_and_empty(self):
        # 2026-11-30 起多张导图：list 返回真实列表（空白 main 不列），read 按 id 读，不存在 / 非法 id 404
        from packs.mindmap import core as mm
        full = {"title": "规划", "revision": 3, "nodes": [{"id": "n1", "text": "根", "color": "", "x": 0, "y": 0}],
                "edges": [{"from": "n1", "to": "n1"}]}
        rows = [{"id": "m0123456789ab", "title": "第二张", "revision": 1, "nodes": 0, "edges": 0, "updated": 20},
                {"id": "main", "title": "规划", "revision": 3, "nodes": 1, "edges": 1, "updated": 10},
                {"id": "mbroken", "title": "坏", "revision": 0, "nodes": 0, "edges": 0, "updated": 0, "broken": True}]
        with mock.patch.object(mm.store, "mindmap_list", return_value=rows):
            d = mm._cap_list({}, None)
            self.assertEqual([r["id"] for r in d["maps"]], ["m0123456789ab", "main"])
            self.assertEqual(d["maps"][1], {"id": "main", "title": "规划", "revision": 3, "nodes": 1, "edges": 1, "updated": 10})
        with mock.patch.object(mm.store, "mindmap_load", return_value=full) as load:
            d = mm._cap_read({}, None)
            self.assertEqual((d["ok"], d["node_count"], d["nodes"][0]["text"]), (True, 1, "根"))
            self.assertNotIn("x", d["nodes"][0])
            load.assert_called_with("main")
            d = mm._cap_read({"id": "m0123456789ab"}, None)
            self.assertEqual(d["id"], "m0123456789ab")
            code, d = mm._cap_read({"id": "../etc"}, None)
            self.assertEqual(code, 404)
        with mock.patch.object(mm.store, "mindmap_load", side_effect=mm.store.MindMapNotFound("x")):
            code, d = mm._cap_read({"id": "other"}, None)
            self.assertEqual(code, 404)
        blank = [{"id": "main", "title": "思维导图", "revision": 0, "nodes": 0, "edges": 0, "updated": 0}]
        with mock.patch.object(mm.store, "mindmap_list", return_value=blank):
            self.assertEqual(mm._cap_list({}, None)["maps"], [])

    def test_registered_and_create_from_text_absent(self):
        from wbcore.plugins import packs as ext
        names = []

        class R(object):
            def __getattr__(self, k):
                return lambda *a, **kw: names.append(a[0]) if k == "capability" else None
        from packs.mindmap import core as mm
        mm.register(R())
        for n in ("mindmap.list", "mindmap.read"):
            self.assertIn(n, names)
        self.assertNotIn("mindmap.create_from_text", names)
        self.assertTrue(ext)


if __name__ == "__main__":
    unittest.main()
