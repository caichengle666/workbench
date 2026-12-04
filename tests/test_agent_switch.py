"""Agent 总开关「让 Agent 直接动手（能撤销的）」与待确认队列（wbcore/agent_confirm.py、capabilities.ask_reason，2026-12-02 二期）。

python3 -m unittest -v tests.test_agent_switch
- 判断：开关开着 / 关着时，有撤销钩子的写一个直接执行、一个进确认（202）；撤销不了的写（ask=send/delete/restore/spend、
  risk=high、没登记 undo）不管开关都进确认；读不进确认；非 Agent 调用方不受开关影响。
- 处理：允许（执行一次、结果回会话、卡片更新、记操作记录）、拒绝（不执行）、超时（注入 _now，视为拒绝）、
  409 只认第一个决定（顺序 + 并发）、允许时提供方已停用 → failed。
- 插件间写 403 cross_write、调自己的写照常、读正常；api_grant 410、旧 _caps 路由 302、cap_grants.json 不删。
- 安全：未登录 401、缺 X-WB 403、Agent 令牌 401（Agent 只能查不能处理）、跨站 Origin / Sec-Fetch-Site 403、请求体超限 413、
  参数不对 400；开关关着时 Agent 直通写路由 403。
- 浏览器（Playwright + /usr/bin/chromium，没有就跳过）：两个上下文（两台设备）同时开首页，都弹窗，B 点「允许这一次」后 A 的弹窗自动关；
  设置页开关切换后持久保存；截图弹窗和开关（桌面 1280 / 手机 390 × 浅色 / 深色），查溢出和对比度（≥4.5，按钮 ≥3），
  写到 AC_SHOTS（默认 /tmp/agent-switch-shots）。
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
from unittest.mock import patch

_STATE = tempfile.mkdtemp(prefix="wb-agent-switch-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import agent_confirm as ac, chat as chat_mod, config, journal, todos, views_assets  # noqa: E402
from wbcore.config import state_path  # noqa: E402
from wbcore.plugins import capabilities as caps, packs as ext  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

SHOTS = os.environ.get("AC_SHOTS", "/tmp/agent-switch-shots")
AID = chat_mod.CHAT_AGENTS[0][0]
AGENT = "agent:" + AID
CALLS = []   # 测试能力被真正执行的记录：(能力名, 参数)


def _handler(name):
    def h(args, ctx):
        CALLS.append((name, dict(args)))
        return {"ok": True, "did": name}
    return h


def _undo(entry, ctx):
    return {"ok": True}


SCHEMA = {"text": {"type": "string", "max": 200, "desc": "内容"}}
# 测试用能力（提供方 core，总是启用）
TEST_CAPS = [("zt.undoable", dict(undo=_undo)), ("zt.noundo", {}), ("zt.send", dict(undo=_undo, ask="send")),
             ("zt.delete", dict(undo=_undo, ask="delete")), ("zt.restore", dict(undo=_undo, ask="restore")),
             ("zt.spend", dict(undo=_undo, ask="spend")), ("zt.high", dict(undo=_undo, risk="high"))]
for _n, _kw in TEST_CAPS:
    caps.register(_n, _handler(_n), caps.CORE, mode="write", schema=SCHEMA, desc="测试写能力 %s；第二句不显示" % _n,
                  label="开关测试", **_kw)
caps.register("zt.read", _handler("zt.read"), caps.CORE, mode="read", schema=SCHEMA, desc="测试读能力", label="开关测试")


def _start():
    app.AUTH["is_default"] = False
    token = "agent-switch-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


def _reset():
    CALLS[:] = []
    for p in (state_path("data", "plugin_confirms.json"), todos.TODOS_FILE):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    data_dir = os.path.dirname(state_path("data", "plugin_confirms.json"))
    if os.path.isdir(data_dir):
        for name in os.listdir(data_dir):
            if name.startswith("plugin_confirms.json.bad-"):
                try:
                    os.remove(os.path.join(data_dir, name))
                except FileNotFoundError:
                    pass
    if not ac.direct_on():
        ac.set_direct(True)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start()
        ext.set_enabled("notes", True)
        cls.tok = chat_mod.agent_tokens()[AID]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _reset()
        self.addCleanup(_reset)

    def raw(self, method, path, body=None, auth=True, xwb=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        h = {}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        h.update(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        text = r.read().decode("utf-8", "replace")
        hd = dict(r.getheaders())
        conn.close()
        try:
            return r.status, hd, json.loads(text)
        except ValueError:
            return r.status, hd, text

    def req(self, *a, **kw):
        st, _, d = self.raw(*a, **kw)
        return st, d

    def agent_http(self, cap, params, conv=""):
        body = {"capability": cap, "params": params}
        if conv:
            body["conv"] = conv
        return self.req("POST", "/api/agent/plugins/call", body, auth=False, xwb=False,
                        headers={"Authorization": "Bearer " + self.tok})

    def ask(self, cap="zt.noundo", text="x"):
        """Agent 调一个要确认的能力 -> confirm_id。"""
        code, out = caps.call(AGENT, cap, {"text": text})
        self.assertEqual(code, 202, out)
        self.assertTrue(out["pending"])
        return out["confirm_id"]

    def decide(self, cid, op, **kw):
        return self.req("POST", "/api/agent-confirm/decide", {"id": cid, "op": op}, **kw)

    def rec(self, cid):
        with open(state_path("data", "plugin_confirms.json"), encoding="utf-8") as f:
            return json.load(f)[cid]


# ====================================================================== 判断
class DecisionTest(_Base):
    def test_switch_on_undoable_runs_noundo_asks(self):
        """开关开着（默认）：有撤销钩子的直接执行；没钩子的进确认。"""
        self.assertTrue(config.agent_direct())
        code, out = caps.call(AGENT, "zt.undoable", {"text": "a"})
        self.assertEqual((code, out.get("did")), (200, "zt.undoable"), out)
        code, out = caps.call(AGENT, "zt.noundo", {"text": "b"})
        self.assertEqual(code, 202, out)
        self.assertEqual(self.rec(out["confirm_id"])["why_kind"], "no_undo")
        self.assertEqual(CALLS, [("zt.undoable", {"text": "a"})], "进确认的那个没执行")
        # 真实能力：todos.create 有撤销钩子 → 直接建
        code, out = caps.call(AGENT, "todos.create", {"title": "开着直接建"})
        self.assertEqual(code, 200, out)

    def test_switch_off_undoable_asks(self):
        """开关关着：有撤销钩子的写也进确认（why_kind=switch_off）；读照常；打开后又直接执行。"""
        ac.set_direct(False)
        self.assertFalse(config.agent_direct())
        code, out = caps.call(AGENT, "zt.undoable", {"text": "a"})
        self.assertEqual(code, 202, out)
        self.assertEqual(self.rec(out["confirm_id"])["why_kind"], "switch_off")
        self.assertIn("让 Agent 直接动手", out["why"])
        code, out = caps.call(AGENT, "todos.create", {"title": "关着要问"})
        self.assertEqual(code, 202, out)
        self.assertEqual([t for t in todos.todos_load() if t.get("title") == "关着要问"], [], "关着时没建")
        code, out = caps.call(AGENT, "zt.read", {"text": "r"})
        self.assertEqual(code, 200, out)
        self.assertEqual(CALLS, [("zt.read", {"text": "r"})])
        # 非 Agent 调用方不受开关影响
        code, out = caps.call("user", "zt.undoable", {"text": "u"})
        self.assertEqual(code, 200, out)
        ac.set_direct(True)
        code, out = caps.call(AGENT, "zt.undoable", {"text": "b"})
        self.assertEqual(code, 200, out)

    def test_irreversible_always_ask(self):
        """撤销不了的（ask=send/delete/restore/spend、risk=high、没 undo）开关开着关着都进确认。"""
        want = {"zt.send": "send", "zt.delete": "delete", "zt.restore": "restore", "zt.spend": "spend",
                "zt.high": "high", "zt.noundo": "no_undo"}
        for on in (True, False):
            ac.set_direct(on)
            for name, kind in want.items():
                code, out = caps.call(AGENT, name, {"text": "x"})
                self.assertEqual(code, 202, (on, name, out))
                cid = out["confirm_id"]
                self.assertEqual(self.rec(cid)["why_kind"], kind, (on, name))
                self.assertEqual(ac.decide(cid, "deny")[0], 200, (on, name))
        self.assertEqual(CALLS, [], "一个都没执行")
        # ask 写法不对登记不上
        with self.assertRaises(ValueError):
            caps.register("zt.badask", _handler("x"), caps.CORE, mode="write", ask="fly")
        with self.assertRaises(ValueError):
            caps.register("zt.readask", _handler("x"), caps.CORE, mode="read", ask="send")
        # 工具清单告诉 Agent 哪些要问
        st, d = self.req("GET", "/api/agent/plugins/tools", auth=False, xwb=False, headers={"Authorization": "Bearer " + self.tok})
        self.assertEqual(st, 200, d)
        self.assertIn("zt.send", json.dumps(d, ensure_ascii=False))

    def test_agent_hidden_write_forbidden_not_asked(self):
        """agent=False 的 write（notify.push、agent.handoff，只给联动规则当动作）：Agent 按名字调 403，不进确认队列（问了也执行不了）。"""
        for name, args in (("notify.push", {"title": "冒充"}), ("agent.handoff", {"agent": AID, "text": "x"})):
            for on in (True, False):
                ac.set_direct(on)
                code, out = caps.call(AGENT, name, args)
                self.assertEqual((code, out.get("error")), (403, "forbidden"), (name, on, out))
        self.assertFalse(os.path.exists(state_path("data", "plugin_confirms.json")), "没建待确认")

    def test_high_non_agent(self):
        """risk=high：用户页面确认（confirmed=True）能执行；包 / 内核调没确认 403。"""
        self.assertEqual(caps.call("core", "zt.high", {"text": "x"})[0], 403)
        self.assertEqual(caps.call("user", "zt.high", {"text": "x"}, confirmed=True)[0], 200)

    def test_direct_routes_blocked_when_off(self):
        """开关关着：Agent 直通写路由（不经能力注册表、没法弹窗）读请求体之前 403 needs_confirm；开着照常。"""
        bearer = {"Authorization": "Bearer " + self.tok}
        ac.set_direct(False)
        st, d = self.req("POST", "/api/agent/jot/create", {"cat": "idea", "body": "关着"}, auth=False, xwb=False, headers=bearer)
        self.assertEqual((st, d.get("error")), (403, "needs_confirm"), d)
        ac.set_direct(True)
        st, d = self.req("POST", "/api/agent/jot/create", {"cat": "idea", "body": "开着"}, auth=False, xwb=False, headers=bearer)
        self.assertEqual(st, 200, d)


# ====================================================================== 处理
class DecideTest(_Base):
    def setUp(self):
        super().setUp()
        self.msgs = []
        self.cards = []

        def append(conv, sender, text, meta=None, **kw):
            self.msgs.append((conv, sender, text, meta))
            return len(self.msgs)
        p1 = patch.object(ac, "chat_append", side_effect=append)
        p2 = patch.object(ac, "chat_card_done", side_effect=lambda conv, mid, done: self.cards.append((conv, mid, done)))
        for p in (p1, p2):
            p.start()
            self.addCleanup(p.stop)

    def test_approve_runs_once_and_reports(self):
        code, out = self.agent_http("zt.noundo", {"text": "发出去的内容"}, conv=AID)
        self.assertEqual(code, 202, out)
        cid = out["confirm_id"]
        self.assertEqual(out["expires_in"], 600)
        card = self.msgs[0]
        self.assertEqual(card[0], AID)
        self.assertEqual(card[3]["card"]["ref"], cid)
        self.assertEqual(card[3]["card"]["buttons"][1][0], "approve")
        # 队列里能看到（人话标题、参数、倒计时）
        st, d = self.req("GET", "/api/agent-confirm")
        self.assertEqual(st, 200)
        it = d["items"][0]
        self.assertEqual(it["id"], cid)
        self.assertEqual(it["title"], "开关测试 · 测试写能力 zt.noundo")
        self.assertIn("text: 发出去的内容", it["params_text"])
        self.assertTrue(590 <= it["left"] <= 600, it)
        self.assertTrue(d["direct"])
        st, d = self.decide(cid, "approve")
        self.assertEqual(st, 200, d)
        self.assertEqual((d["ok"], d["status"]), (True, "done"))
        self.assertEqual(CALLS, [("zt.noundo", {"text": "发出去的内容"})])
        r = self.rec(cid)
        self.assertEqual((r["status"], r["decided_via"], r["code"]), ("done", "popup", 200))
        self.assertEqual(r["result"]["did"], "zt.noundo")
        self.assertIn("我允许了这一次", self.msgs[-1][2])
        self.assertEqual(self.msgs[-1][1], "user")
        self.assertEqual(self.cards[-1][2], "已执行")
        self.assertEqual(self.req("GET", "/api/agent-confirm")[1]["items"], [])
        # 执行成功照常记操作记录（没有撤销钩子 → 不能撤销）
        e = journal.listing(10)["items"][0]
        self.assertEqual(e["cap"], "zt.noundo")
        # Agent 查结果
        st, d = self.req("GET", "/api/agent/plugins/confirm?id=" + cid, auth=False, xwb=False,
                         headers={"Authorization": "Bearer " + self.tok})
        self.assertEqual((st, d["confirm"]["status"]), (200, "done"), d)

    def test_switch_off_approve_executes_real_todo(self):
        ac.set_direct(False)
        code, out = caps.call(AGENT, "todos.create", {"title": "允许后才建"})
        self.assertEqual(code, 202)
        self.assertFalse([t for t in todos.todos_load() if t.get("title") == "允许后才建"])
        st, d = self.decide(out["confirm_id"], "approve")
        self.assertEqual((st, d["status"]), (200, "done"), d)
        self.assertEqual(len([t for t in todos.todos_load() if t.get("title") == "允许后才建"]), 1)
        self.assertTrue(journal.listing(10)["items"][0]["can_undo"], "允许后执行的照常能撤销")

    def test_deny(self):
        cid = self.ask()
        st, d = self.decide(cid, "deny")
        self.assertEqual((st, d["status"]), (200, "denied"), d)
        self.assertEqual(CALLS, [])
        self.assertEqual(self.rec(cid)["status"], "denied")
        self.assertEqual(self.req("GET", "/api/agent-confirm")[1]["items"], [])

    def test_deny_tells_agent_in_conv(self):
        code, out = caps.call(AGENT, "zt.send", {"text": "x"}, {"conv": AID})
        st, d = self.decide(out["confirm_id"], "deny")
        self.assertEqual(st, 200)
        self.assertIn("不执行", self.msgs[-1][2])
        self.assertEqual(self.cards[-1][2], "已拒绝")

    def test_timeout_is_deny(self):
        code, out = caps.call(AGENT, "zt.noundo", {"text": "x"}, {"conv": AID})
        cid = out["confirm_id"]
        t0 = time.time()
        with patch.object(ac, "_now", return_value=t0 + 599):
            self.assertEqual(len(self.req("GET", "/api/agent-confirm")[1]["items"]), 1, "还没到 10 分钟")
        with patch.object(ac, "_now", return_value=t0 + 601):
            self.assertEqual(self.req("GET", "/api/agent-confirm")[1]["items"], [])
            self.assertEqual(self.rec(cid)["status"], "expired")
            st, d = self.decide(cid, "approve")
            self.assertEqual((st, d["status"]), (409, "expired"), d)
        self.assertEqual(CALLS, [])
        self.assertIn("视为拒绝", self.msgs[-1][2])
        self.assertEqual(self.cards[-1][2], "已超时（视为拒绝）")
        self.assertEqual(ac.sweep(), 0, "只处理一次")

    def test_first_decision_wins(self):
        cid = self.ask()
        self.assertEqual(self.decide(cid, "deny")[0], 200)
        st, d = self.decide(cid, "approve")
        self.assertEqual((st, d["status"]), (409, "denied"), d)
        self.assertEqual(CALLS, [])
        cid = self.ask()
        self.assertEqual(self.decide(cid, "approve")[0], 200)
        self.assertEqual(self.decide(cid, "approve")[0], 409)
        self.assertEqual(self.decide(cid, "deny")[0], 409)
        self.assertEqual(len(CALLS), 1)
        # 会话卡片那条路（agent_tools.user_confirm）和弹窗走同一个 decide：处理过的也 409
        self.assertEqual(ac.decide(cid, "approve", "chat")[0], 409)

    def test_concurrent_decide_once(self):
        cid = self.ask()
        res = []
        go = threading.Event()

        def one(op):
            go.wait()
            res.append(self.decide(cid, op)[0])
        ts = [threading.Thread(target=one, args=("approve" if i % 2 else "deny",)) for i in range(8)]
        for t in ts:
            t.start()
        go.set()
        for t in ts:
            t.join(30)
        self.assertEqual(sorted(res).count(200), 1, res)
        self.assertEqual(sorted(res).count(409), 7, res)
        self.assertLessEqual(len(CALLS), 1)

    def test_approve_when_provider_gone_fails(self):
        ext.set_enabled("notes", True)
        ac.set_direct(False)
        code, out = caps.call(AGENT, "notes.create", {"title": "停用后", "body": "x"})
        self.assertEqual(code, 202, out)
        ext.set_enabled("notes", False)
        try:
            st, d = self.decide(out["confirm_id"], "approve")
            self.assertEqual((st, d["ok"], d["status"], d["code"]), (200, False, "failed", 409), d)
        finally:
            ext.set_enabled("notes", True)

    def test_slow_approved_write_finishes_late_once(self):
        """慢能力先显示仍在执行，晚到成功回写确认与操作记录，handler 只运行一次。"""
        ran = []

        def slow(args, ctx):
            ran.append(dict(args))
            time.sleep(0.18)
            return {"ok": True, "did": "slow-write"}

        caps.register("zt.slow", slow, caps.CORE, mode="write", schema=SCHEMA, desc="慢确认测试",
                      label="开关测试", timeout=0.04)
        self.addCleanup(lambda: caps._CAPS.pop("zt.slow", None))
        code, ask_out = caps.call(AGENT, "zt.slow", {"text": "只做一次"}, {"conv": AID})
        self.assertEqual(code, 202, ask_out)
        cid = ask_out["confirm_id"]

        st, first = self.decide(cid, "approve")
        self.assertEqual((st, first.get("status")), (200, "running_late"), first)
        self.assertFalse(first.get("ok"), "首次响应不能谎报失败或成功")
        deadline = time.time() + 3
        while time.time() < deadline and self.rec(cid)["status"] != "done_late":
            time.sleep(0.01)
        self.assertEqual(self.rec(cid)["status"], "done_late")
        self.assertEqual(ran, [{"text": "只做一次"}])
        self.assertEqual(self.rec(cid)["result"]["did"], "slow-write")
        self.assertIn("执行较慢，已在后台完成", self.rec(cid)["msg"])
        self.assertEqual(ac.get(cid)[1]["confirm"]["status"], "done_late")
        entry = next(x for x in journal.listing(20)["items"] if x["cap"] == "zt.slow")
        self.assertEqual(entry["late_status"], "done_late")
        self.assertEqual(entry["status_text"], "执行较慢，已在后台完成")
        texts = [m[2] for m in self.msgs]
        running_at = next(i for i, text in enumerate(texts) if "可能还在执行" in text)
        done_at = next(i for i, text in enumerate(texts) if "执行较慢，已在后台完成" in text)
        self.assertLess(running_at, done_at, "Agent 先收到仍在执行，后收到晚到完成")

    def test_bad_args(self):
        cid = self.ask()
        for body in ({"id": cid, "op": "maybe"}, {"id": "nope", "op": "deny"}, {"id": cid}, {"op": "deny"}, [1], "x"):
            self.assertEqual(self.req("POST", "/api/agent-confirm/decide", body)[0], 400, body)
        self.assertEqual(self.decide("0" * 16, "deny")[0], 404)
        for body in ({"on": "false"}, {"on": 1}, {}, [True]):
            self.assertEqual(self.req("POST", "/api/agent-confirm/switch", body)[0], 400, body)
        self.assertTrue(ac.direct_on())
        self.assertEqual(self.rec(cid)["status"], "pending")


class QueueRecoveryTest(_Base):
    def test_pending_limit_per_agent(self):
        for i in range(ac.MAX_PENDING_PER_AGENT):
            code, out = caps.call(AGENT, "zt.noundo", {"text": "待确认%d" % i})
            self.assertEqual(code, 202, out)
        code, out = caps.call(AGENT, "zt.noundo", {"text": "超出上限"})
        self.assertEqual((code, out.get("error")), (429, "too_many_pending"), out)
        self.assertEqual(len(ac.pending()), ac.MAX_PENDING_PER_AGENT)

    def test_expired_pending_does_not_block_new_call(self):
        now = time.time()
        for i in range(ac.MAX_PENDING_PER_AGENT):
            self.assertEqual(caps.call(AGENT, "zt.noundo", {"text": "过期%d" % i})[0], 202)
        with patch.object(ac, "_now", return_value=now + ac.TTL + 1):
            code, out = caps.call(AGENT, "zt.noundo", {"text": "到期后新建"})
            self.assertEqual(code, 202, out)
            self.assertEqual(len(ac.pending()), 1)

    def test_pending_deduplicates_canonical_params(self):
        name = "zt.dedupe"
        caps.register(name, _handler(name), caps.CORE, mode="write",
                      schema={"left": {"type": "string", "max": 30},
                              "right": {"type": "string", "max": 30}},
                      desc="规范化去重测试", label="开关测试")
        self.addCleanup(lambda: caps._CAPS.pop(name, None))
        code1, first = caps.call(AGENT, name, {"left": "A", "right": "B"})
        code2, second = caps.call(AGENT, name, {"right": "B", "left": "A"})
        self.assertEqual((code1, code2), (202, 202))
        self.assertEqual(first["confirm_id"], second["confirm_id"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(len(ac.pending()), 1)

    def test_trim_keeps_pending_records(self):
        cid = self.ask("zt.noundo", "保留中的确认")
        # 先临时放宽测试环境的存储阈值，建立真实的 200 条已处理记录 + 1 条 pending。
        with patch.object(ac, "MAX_KEEP", 1000):
            with ac._Tx() as rows:
                rows.clear()
                rows[cid] = self.rec(cid)
                for i in range(200):
                    key = "processed-%03d" % i
                    rows[key] = {"id": key, "agent": "old-agent", "status": "done", "at": i}
        code, out = caps.call(AGENT, "zt.noundo", {"text": "新建待确认"})
        self.assertEqual(code, 202, out)
        with ac._lock:
            rows = ac._load()
        self.assertIn(cid, rows, "裁剪不能删除仍在等待的确认")
        self.assertIn(out["confirm_id"], rows)
        self.assertLessEqual(len(rows), ac.MAX_KEEP)

    def test_restart_recovers_running_and_running_late(self):
        running_id, late_id = "a" * 16, "b" * 16
        with ac._Tx() as rows:
            rows.clear()
            rows[running_id] = {"id": running_id, "agent": AID, "caller": AGENT,
                                "status": "running", "at": int(time.time())}
            rows[late_id] = {"id": late_id, "agent": AID, "caller": AGENT,
                             "status": "running_late", "at": int(time.time())}
        self.assertEqual(ac._recover_running(), 2)
        self.assertEqual(self.rec(running_id)["status"], "failed")
        self.assertEqual(self.rec(late_id)["status"], "failed")
        self.assertEqual(self.rec(late_id)["msg"], ac.RESTART_UNKNOWN)
        self.assertEqual(self.rec(late_id)["result"]["error"], "result_unknown")

    def test_late_recent_only_returns_recent_records(self):
        """返工 R-1：几天前的 done_late 不再返回；返回的每条带 late_age。"""
        now = int(time.time())
        old_id, new_id, run_id = "d" * 16, "e" * 16, "f" * 16
        with ac._Tx() as rows:
            rows.clear()
            rows[old_id] = {"id": old_id, "agent": AID, "caller": AGENT, "status": "done_late",
                            "at": now - 3 * 86400, "done_at": now - 3 * 86400 + 60}
            rows[new_id] = {"id": new_id, "agent": AID, "caller": AGENT, "status": "done_late",
                            "at": now - 120, "done_at": now - 30}
            rows[run_id] = {"id": run_id, "agent": AID, "caller": AGENT, "status": "running_late",
                            "at": now - 7200, "late_started_at": now - 7000}
        late = {x["id"]: x for x in ac.late_recent()}
        self.assertNotIn(old_id, late, "超出 LATE_WINDOW 的 done_late 不再返回")
        self.assertIn(new_id, late)
        self.assertIn(run_id, late, "running_late 一直返回到它结束")
        self.assertLess(late[new_id]["late_age"], 120)
        self.assertGreaterEqual(late[run_id]["late_age"], 7000)

    def test_corrupt_queue_is_backed_up_before_write(self):
        path = ac._file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        original = "{invalid JSON: keep this intact"
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)
        with ac._Tx() as rows:
            rows["c" * 16] = {"id": "c" * 16, "agent": AID, "status": "pending", "at": int(time.time())}
        data_dir = os.path.dirname(path)
        bad = [os.path.join(data_dir, n) for n in os.listdir(data_dir)
               if n.startswith("plugin_confirms.json.bad-")]
        self.assertEqual(len(bad), 1)
        with open(bad[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), original)
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["c" * 16]["status"], "pending")

    def test_corrupt_queue_backup_failure_preserves_original(self):
        path = ac._file()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        original = "{invalid JSON: preserve this sole copy"
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)
        with patch("wbcore.util.os.replace", side_effect=PermissionError("backup blocked")):
            with self.assertRaisesRegex(OSError, "确认队列坏文件备份失败"):
                with ac._Tx():
                    pass
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), original)
        data_dir = os.path.dirname(path)
        bad = [n for n in os.listdir(data_dir) if n.startswith("plugin_confirms.json.bad-")]
        self.assertEqual(bad, [])


# ====================================================================== 插件间写 / 旧授权层
class CrossAndLegacyTest(_Base):
    def test_cross_write_403_read_ok(self):
        code, out = caps.call("pack:notes", "todos.create", {"title": "别人的写"})
        self.assertEqual((code, out["error"]), (403, "cross_write"), out)
        self.assertIn("改发事件", out["msg"])
        code, out = caps.call("plugin:demo", "zt.undoable", {"text": "x"})
        self.assertEqual((code, out["error"]), (403, "cross_write"))
        self.assertEqual(CALLS, [])
        self.assertEqual(caps.call("pack:notes", "todos.list", {})[0], 200, "读不受影响")
        self.assertEqual(caps.call("plugin:demo", "zt.read", {"text": "r"})[0], 200)
        # 调自己的写照常（不受总开关影响）
        ac.set_direct(False)
        code, out = caps.call("pack:notes", "notes.create", {"title": "自己的写", "body": "x"})
        self.assertEqual(code, 200, out)

    def test_grant_410_caps_302_and_old_file_kept(self):
        old = state_path("data", "cap_grants.json")
        os.makedirs(os.path.dirname(old), exist_ok=True)
        with open(old, "w", encoding="utf-8") as f:
            json.dump({"agent:*": ["files.save_version"]}, f)
        st, d = self.req("POST", "/api/capabilities/grants", {"op": "grant", "caller": "agent:*", "capability": "todos.create"})
        self.assertEqual((st, d["error"]), (410, "gone"), d)
        self.assertEqual(self.req("POST", "/api/capabilities/grants", {"op": "grant"},
                                  headers={"Origin": "https://evil.example"})[0], 403)
        self.assertTrue(os.path.exists(old), "旧授权文件不删")
        st, hd, _ = self.raw("GET", "/?mode=plugins&view=_caps")
        self.assertEqual(st, 302)
        self.assertEqual(hd["Location"], "/?mode=settings#acSet")
        st, hd, _ = self.raw("GET", "/?mode=plugins&view=_caps&_wb_player_frame=1")
        self.assertEqual((st, hd["Location"]), (302, "/?mode=settings&_wb_player_frame=1#acSet"))
        # 能力列表不再有授权字段，多了 undoable / ask
        st, d = self.req("GET", "/api/capabilities")
        c = next(x for x in d["capabilities"] if x["name"] == "zt.send")
        self.assertEqual((c["undoable"], c["ask"]), (True, "send"))
        self.assertNotIn("grants", d)


# ====================================================================== 安全
class SecurityTest(_Base):
    def test_auth_xwb_origin_size_token(self):
        cid = self.ask()
        bearer = {"Authorization": "Bearer " + self.tok}
        for path, body in (("/api/agent-confirm/decide", {"id": cid, "op": "approve"}), ("/api/agent-confirm/switch", {"on": False})):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, xwb=False)[0], 403, path)
            self.assertEqual(self.req("POST", path, body, auth=False, headers=bearer)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, auth=False, xwb=False, headers=bearer)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, headers={"Origin": "https://evil.example"})[0], 403, path)
            self.assertEqual(self.req("POST", path, body, headers={"Sec-Fetch-Site": "cross-site"})[0], 403, path)
            big = json.dumps(dict(body, pad="y" * 9000)).encode()
            try:
                self.assertEqual(self.req("POST", path, big)[0], 413, path)
            except (BrokenPipeError, ConnectionResetError):
                pass    # 服务端按 Content-Length 先回 413 并断开，客户端还在发送时会断管，同样算拒绝（同 test_notes_pack）
        self.assertEqual(self.req("GET", "/api/agent-confirm", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/agent-confirm", xwb=False)[0], 403)
        self.assertEqual(self.req("GET", "/api/agent-confirm", auth=False, headers=bearer)[0], 401)
        # Agent 没有处理确认的路由
        for path in ("/api/agent/agent-confirm/decide", "/api/agent/plugins/confirm/decide", "/api/agent/agent-confirm/switch"):
            self.assertIn(self.req("POST", path, {"id": cid, "op": "approve"}, auth=False, xwb=False, headers=bearer)[0],
                          (400, 404), path)
        self.assertEqual(self.rec(cid)["status"], "pending", "被拒的请求都没处理")
        self.assertTrue(ac.direct_on(), "开关没被改")
        self.assertEqual(CALLS, [])
        # 同源可以
        st, d = self.req("POST", "/api/agent-confirm/decide", {"id": cid, "op": "deny"},
                         headers={"Origin": "http://127.0.0.1:%d" % self.server.server_port, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200, d)

    def test_switch_persists_and_audits(self):
        st, d = self.req("POST", "/api/agent-confirm/switch", {"on": False})
        self.assertEqual((st, d["direct"]), (200, False))
        with open(config.INSTANCE_FILE, encoding="utf-8") as f:
            self.assertIs(json.load(f)["agent_direct"], False)
        self.assertFalse(self.req("GET", "/api/agent-confirm")[1]["direct"])
        with open(state_path("data", "plugin_calls.log"), encoding="utf-8") as f:
            self.assertIn("user agent-direct off", f.read())
        st, d = self.req("POST", "/api/agent-confirm/switch", {"on": True})
        self.assertEqual((st, d["direct"]), (200, True))
        # 配置写错类型：校验报错
        self.assertIn("agent_direct 必须是 true / false", config._instance_shape_errors({"agent_direct": "yes"}))
        self.assertEqual(config._instance_shape_errors({"agent_direct": False}), [])

    def test_queue_file_private(self):
        self.ask()
        mode = os.stat(state_path("data", "plugin_confirms.json")).st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_static_es5_and_version(self):
        st, body = self.req("GET", "/?mode=home&_wb_player_frame=1")
        self.assertEqual(views_assets.AC_VER, "20261204ac8")
        self.assertIn("/static/agent-confirm.js?v=" + views_assets.AC_VER, body)
        self.assertIn("/static/agent-confirm.css?v=" + views_assets.AC_VER, body)
        st, body = self.req("GET", "/?mode=settings&_wb_player_frame=1")
        self.assertIn('id="acSet"', body)
        for name in ("agent-confirm.js", "agent-confirm.css"):
            self.assertEqual(self.req("GET", "/static/%s?v=%s" % (name, views_assets.AC_VER), xwb=False)[0], 200)
        with open(os.path.join(str(REPO_ROOT), "static", "agent-confirm.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotRegex(js, r"=>|\blet\b|\bconst\b|`", "ES5")
        self.assertIn("running_late", js)
        self.assertIn("done_late", js)
        self.assertIn("wb_ac_late_seen", js, "慢执行提示按 id 记进 localStorage，同一条只提示一次")
        self.assertIn("late_age", js, "只提示最近几分钟内的慢执行记录")
        self.assertIn("用户插件和 Agent 试跑的草稿代码在服务器上直接运行，不受这个开关约束。只启用你信任的插件。", js)
        self.assertIn("esc(cur.agent", js, "Agent 名、标题转义后再进 innerHTML")


# ====================================================================== 浏览器
@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BrowserTest(_Base):
    CHECK_JS = r"""(sel) => {
      function rgb(s){var m=/rgba?\(([^)]+)\)/.exec(s||'');if(!m)return null;var p=m[1].split(',').map(parseFloat);return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1};}
      function lum(c){function f(v){v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4);}return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b);}
      function bg(e){while(e){var c=rgb(getComputedStyle(e).backgroundColor);if(c&&c.a>0.5)return c;e=e.parentElement;}
        return document.documentElement.getAttribute('data-theme')==='dark'?{r:15,g:23,b:42,a:1}:{r:255,g:255,b:255,a:1};}
      var root=document.querySelector(sel), out=[], r=root.getBoundingClientRect();
      if(r.left<-0.5||r.right>window.innerWidth+0.5) out.push('框超出屏幕宽');
      if(r.bottom>window.innerHeight+0.5&&getComputedStyle(root).position==='fixed') out.push('框超出屏幕高');
      Array.prototype.forEach.call(root.querySelectorAll('*'),function(e){
        var x=e.getBoundingClientRect(); if(!x.width||!x.height) return;
        var st=getComputedStyle(e); if(st.visibility==='hidden'||st.display==='none') return;
        if(x.right>r.right+1||x.left<r.left-1) out.push('超出：'+e.className+' '+(e.textContent||'').slice(0,20));
        var own=Array.prototype.some.call(e.childNodes,function(n){return n.nodeType===3&&n.textContent.trim();});
        if(!own) return;
        if(e.scrollWidth>e.clientWidth+1&&st.overflow==='hidden'&&st.textOverflow!=='ellipsis') out.push('文字被截：'+e.className);
        var fg=rgb(st.color), b=bg(e); if(!fg) return;
        var L1=lum(fg),L2=lum(b),cr=(Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);
        var need=(e.tagName==='BUTTON'||parseFloat(st.fontSize)>=18)?3:4.5;
        if(cr<need) out.push('对比度 '+cr.toFixed(2)+'：'+e.tagName+'.'+e.className+' '+(e.textContent||'').slice(0,12));
      });
      return out;}"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.makedirs(SHOTS, exist_ok=True)
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()
        super().tearDownClass()

    def page(self, mode="home", w=1280, h=860, mobile=False, theme="light"):
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s');}catch(e){}" % theme)
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?mode=%s" % (self.server.server_port, mode), wait_until="load")
        pg.wait_for_selector("#wbPlayerFrame")
        fr = None
        for _ in range(150):
            fr = next((f for f in pg.frames if f != pg.main_frame and ("mode=" + mode) in f.url), None)
            if fr:
                break
            pg.wait_for_timeout(100)
        self.assertIsNotNone(fr, "没找到 %s 的 frame" % mode)
        fr.wait_for_load_state("load")
        fr.wait_for_function("() => !!window.WBAgentConfirm")
        self.addCleanup(ctx.close)
        return pg, fr, errs

    def check(self, fr, sel):
        return fr.evaluate(self.CHECK_JS, sel)

    def wait_popup(self, fr, title_part, timeout=15000):
        fr.wait_for_function("(t) => { var m=document.getElementById('acModal');"
                             " return m && m.classList.contains('open') && document.getElementById('acTitle').textContent.indexOf(t)>=0; }",
                             arg=title_part, timeout=timeout)

    def test_two_devices_b_approves_a_closes(self):
        pa, fa, ea = self.page()
        pb, fb, eb = self.page()
        code, out = caps.call(AGENT, "zt.send", {"text": "发给客户的报价 <b>不加粗</b>"})
        self.assertEqual(code, 202)
        cid = out["confirm_id"]
        # 两台设备都靠实时广播弹出来（不刷新页面）
        self.wait_popup(fa, "测试写能力 zt.send")
        self.wait_popup(fb, "测试写能力 zt.send")
        self.assertIn("对外发送", fa.inner_text("#acWhy"))
        self.assertIn("<b>不加粗</b>", fa.inner_text("#acParams"), "参数按文字显示，不当 HTML")
        self.assertEqual(fa.locator("#acParams b").count(), 0)
        fb.click("#acOk")
        fb.wait_for_function("() => !document.getElementById('acModal').classList.contains('open')", timeout=15000)
        fa.wait_for_function("() => !document.getElementById('acModal').classList.contains('open')", timeout=15000)
        self.assertEqual(self.rec(cid)["status"], "done")
        self.assertEqual(CALLS, [("zt.send", {"text": "发给客户的报价 <b>不加粗</b>"})], "只执行一次")
        fa.wait_for_function("() => /已在别处处理/.test((document.getElementById('wbcToast')||{}).textContent||'')", timeout=5000)
        # 稍后：× 收起后右下角留小标，点开再弹；B 拒绝
        self.ask("zt.delete")
        self.wait_popup(fa, "zt.delete")
        self.wait_popup(fb, "zt.delete")
        fa.click("#acLater")
        fa.wait_for_selector("#acPill:not([hidden])")
        self.assertIn("1 条等你确认", fa.inner_text("#acPill"))
        fb.click("#acDeny")
        fa.wait_for_selector("#acPill", state="hidden", timeout=15000)
        self.assertEqual(len(CALLS), 1)
        self.assertEqual(ea + eb, [])

    def test_late_toast_once_and_only_recent(self):
        """返工 R-1：旧的 done_late 不弹；新的只弹一次，切页 / 刷新后不再弹。"""
        now = int(time.time())
        with ac._Tx() as rows:
            rows.clear()
            rows["9" * 16] = {"id": "9" * 16, "agent": AID, "caller": AGENT, "status": "done_late",
                              "at": now - 1800, "done_at": now - 1200}     # 20 分钟前：服务端还回，前端不弹
            rows["8" * 16] = {"id": "8" * 16, "agent": AID, "caller": AGENT, "status": "done_late",
                              "at": now - 60, "done_at": now - 10}
        count = ("() => { var n = window.__lateToasts || 0; return n; }")
        hook = ("() => { window.__lateToasts = 0; var t = WBC.toast; WBC.toast = function (m, o) {"
                " if (/执行较慢/.test(m)) { window.__lateToasts++; } return t.apply(this, arguments); };"
                " try { localStorage.removeItem('wb_ac_late_seen'); } catch (e) {} WBAgentConfirm.reload(); }")
        pg, fr, errs = self.page("home")
        pg.wait_for_timeout(800)
        fr.evaluate(hook)
        fr.wait_for_function("() => (window.__lateToasts || 0) >= 1", timeout=8000)
        pg.wait_for_timeout(800)
        self.assertEqual(fr.evaluate(count), 1, "只弹最近那条，而且只弹一次")
        seen = fr.evaluate("() => JSON.parse(localStorage.getItem('wb_ac_late_seen') || '{}')")
        self.assertEqual(seen.get("8" * 16), "done_late")
        self.assertEqual(seen.get("9" * 16), "done_late", "旧记录也记下，以后不再看")
        # 同一浏览器开别的页面：不再弹
        fr.evaluate("() => { window.__lateToasts = 0; var t = WBC.toast; WBC.toast = function (m, o) {"
                    " if (/执行较慢/.test(m)) { window.__lateToasts++; } return t.apply(this, arguments); }; WBAgentConfirm.reload(); }")
        pg.wait_for_timeout(1500)
        self.assertEqual(fr.evaluate(count), 0)
        pg2 = pg.context.new_page()
        pg2.add_init_script("window.__lateToasts = 0;")
        pg2.goto("http://127.0.0.1:%d/?mode=settings" % self.server.server_port, wait_until="load")
        pg2.wait_for_timeout(2500)
        fr2 = next(f for f in pg2.frames if "mode=settings" in f.url)
        self.assertNotIn("执行较慢", fr2.evaluate("() => (document.getElementById('wbcToast') || {}).textContent || ''"))
        self.assertEqual(errs, [])

    def test_switch_persists_in_settings(self):
        pg, fr, errs = self.page("settings")
        fr.wait_for_selector("#acSw[aria-checked='true']")
        fr.click("#acSw")
        fr.wait_for_selector("#acSw[aria-checked='false']:not([disabled])")
        self.assertFalse(config.agent_direct())
        with open(config.INSTANCE_FILE, encoding="utf-8") as f:
            self.assertIs(json.load(f)["agent_direct"], False)
        fr.evaluate("() => location.reload()")
        fr.wait_for_load_state("load")
        fr.wait_for_selector("#acSw[aria-checked='false']")
        self.assertIn("关着", fr.inner_text("#acSet"))
        fr.click("#acSw")
        fr.wait_for_selector("#acSw[aria-checked='true']:not([disabled])")
        self.assertTrue(config.agent_direct())
        self.assertEqual(errs, [])

    def _shots(self, tag, w, h, mobile, theme):
        _reset()
        CALLS[:] = []
        pg, fr, errs = self.page(w=w, h=h, mobile=mobile, theme=theme)
        caps.call(AGENT, "zt.send", {"text": "张三您好，附件是 12 月样品 A 报价单，含税价 7820 元，交货期 7 天。" * 2})
        self.ask("zt.noundo", "第二条")
        self.wait_popup(fr, "zt.send")
        pg.wait_for_timeout(600)
        probs = self.check(fr, "#acModal .ac-box")
        self.assertEqual(probs, [], (tag, probs))
        self.assertTrue(fr.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), "不横向溢出")
        self.assertIn("后面还有 1 条", fr.inner_text("#acMeta"))
        pg.screenshot(path=os.path.join(SHOTS, "ac-%s-popup.png" % tag))
        # 设置页开关（开 / 关各一张，截关着的）
        pg2, fs, errs2 = self.page("settings", w=w, h=h, mobile=mobile, theme=theme)
        if fs.evaluate("() => document.getElementById('acModal') && document.getElementById('acModal').classList.contains('open')"):
            fs.click("#acLater")
        fs.wait_for_selector("#acSw")
        fs.evaluate("() => document.getElementById('acSet').scrollIntoView({block:'center'})")
        fs.click("#acSw")
        fs.wait_for_selector("#acSw[aria-checked='false']:not([disabled])")
        pg2.wait_for_timeout(300)
        probs = self.check(fs, "#acSet")
        self.assertEqual(probs, [], (tag, probs))
        self.assertTrue(fs.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"))
        pg2.screenshot(path=os.path.join(SHOTS, "ac-%s-switch.png" % tag))
        fs.locator("#acSet").screenshot(path=os.path.join(SHOTS, "ac-%s-switch-card.png" % tag))
        self.assertEqual(errs + errs2, [])

    def test_shots_desktop_light(self):
        self._shots("desktop-light", 1280, 860, False, "light")

    def test_shots_desktop_dark(self):
        self._shots("desktop-dark", 1280, 860, False, "dark")

    def test_shots_mobile_light(self):
        self._shots("mobile-light", 390, 844, True, "light")

    def test_shots_mobile_dark(self):
        self._shots("mobile-dark", 390, 844, True, "dark")


if __name__ == "__main__":
    unittest.main()
