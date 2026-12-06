"""事件总线 + 联动规则（wbcore/plugins/events.py、wbcore/plugins/rules.py，2026-11-28 插件互通第二期）。

覆盖：声明 / 未声明事件、payload 校验、条件每种运算符和缺字段、模板渲染与注入、去重、冷却、每小时上限触发后暂停、
重试和死信、防环（A 触发 B 再触发 A）、队列满、坏的 rules.json、并发增删改、未登录 / 缺 X-WB / 跨站、
Agent 提议后默认不启用、Agent 不能启用规则、试运行不产生副作用、三个模板端到端（webpush、handoff 打桩）、
待办「联动建」标记、关停时线程退出；浏览器：联动页用模板建规则、试运行、启停、删除（桌面 + 手机，截图 /tmp/rules-*.png）。

用法：python3 -m unittest -v tests.test_events_rules（浏览器部分要 Playwright + /usr/bin/chromium）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import glob
import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-rules-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import calhub, todos, webpush, work_records  # noqa: E402
from wbcore.plugins import events, packs as ext, handoff, agent_tools as plugintools, rules  # noqa: E402
from wbcore.plugins import capabilities as caps  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

PID = "evtest"
CALLS = []            # 测试能力收到的调用 (能力名, args, caller)
FLAKY = {"fail": 0}   # evtest.flaky 还要失败几次
LOCK = threading.Lock()


def _rec(name):
    def fn(args, ctx):
        with LOCK:
            CALLS.append((name, dict(args), ctx.caller))
        return {"ok": True}
    return fn


def _flaky(args, ctx):
    with LOCK:
        CALLS.append(("evtest.flaky", dict(args), ctx.caller))
        if FLAKY["fail"] > 0:
            FLAKY["fail"] -= 1
            raise RuntimeError("暂时不行")
    return {"ok": True}


def _reject(args, ctx):
    with LOCK:
        CALLS.append(("evtest.reject", dict(args), ctx.caller))
    return 400, {"ok": False, "msg": "参数不对（测试）"}


def _emit_other(target):
    def fn(args, ctx):
        with LOCK:
            CALLS.append(("emit->" + target, dict(args), ctx.caller))
        events.emit("pack:" + PID, target, {"n": int(args.get("n") or 0) + 1})
        return {"ok": True}
    return fn


def _slow(args, ctx):
    time.sleep(0.6)
    with LOCK:
        CALLS.append(("evtest.slow", dict(args), ctx.caller))
    return {"ok": True}


PING_SCHEMA = {"n": {"type": "integer", "desc": "数"}, "tag": {"type": "string", "max": 50, "desc": "标签"},
               "key": {"type": "string", "max": 50}, "flag": {"type": "boolean"}, "price": {"type": "number"},
               "tags": {"type": "array", "items": "string", "max": 10}, "name": {"type": "string", "max": 200}}
RA = {"rule_action": True}


def setUpModule():
    ext.PACKS[PID] = {"id": PID, "manifest": {"name": "事件测试包"}, "module": None, "error": "", "order": 99}
    ext.set_enabled(PID, True)
    r = ext.Registrar(PID)
    r.event("evtest.ping", schema=PING_SCHEMA, desc="测试事件", sample={"n": 1, "tag": "a", "price": 3.5, "name": "样例甲"})
    r.event("evtest.pong", schema={"n": {"type": "integer"}}, desc="测试事件 2")
    r.capability("evtest.record", _rec("evtest.record"), mode="write", meta=RA,
                 schema={"text": {"type": "string", "max": 20}, "n": {"type": "integer"}, "on": {"type": "boolean"}})
    r.capability("evtest.need", _rec("evtest.need"), mode="write", meta=RA,
                 schema={"text": {"type": "string", "required": True, "max": 50}})
    r.capability("evtest.flaky", _flaky, mode="write", meta=RA)
    r.capability("evtest.reject", _reject, mode="write", meta=RA)
    r.capability("evtest.emit_pong", _emit_other("evtest.pong"), mode="write", meta=RA, schema={"n": {"type": "integer"}})
    r.capability("evtest.emit_ping", _emit_other("evtest.ping"), mode="write", meta=RA, schema={"n": {"type": "integer"}})
    r.capability("evtest.slow", _slow, mode="write", meta=RA)
    r.capability("evtest.ask", _rec("evtest.ask"), mode="write", meta=RA, ask="delete")
    r.capability("evtest.read", _rec("evtest.read"))
    r.capability("evtest.high", _rec("evtest.high"), mode="write", risk="high", meta=RA)
    r.capability("evtest.noopt", _rec("evtest.noopt"), mode="write")
    events.RETRY_DELAYS = (0.05, 0.05, 0.05)
    rules.TEMPLATES.insert(0, TEST_TPL)   # 开源版没有带事件的行业包：用测试包的事件做一条「建待办 + 发通知」模板


# 测试专用模板（放在模板列表第一个）：价格 ≥ 3 → 建待办 + 发手机通知
TEST_TPL = {"key": "evtest_move", "title": "测试：价格超过 3 → 建待办 + 发手机通知", "desc": "测试模板",
            "rule": {"name": "测试异动建待办", "event": "evtest.ping",
                     "conditions": [{"field": "price", "op": ">=", "value": 3}],
                     "actions": [{"capability": "todos.create",
                                  "args": {"title": "测试：{{payload.name}} 价格 {{payload.price}}",
                                           "due_date": "2026-11-28", "priority": "high"}},
                                 {"capability": "notify.push",
                                  "args": {"title": "测试异动：{{payload.name}} {{payload.price}}",
                                           "body": "标签 {{payload.tag}}", "url": "/?mode=plugins"}}],
                     "cooldown": 600, "hourly_limit": 30}}


def tearDownModule():
    if TEST_TPL in rules.TEMPLATES:
        rules.TEMPLATES.remove(TEST_TPL)
    events.stop()
    caps.unregister_provider(PID)
    events.unregister_provider(PID)
    ext.PACKS.pop(PID, None)
    ext._enabled_cache["map"] = None
    left = [t.name for t in threading.enumerate() if t.name == "wb-events" and t.is_alive()]
    assert not left, left


def _reset():
    events.stop()
    events.clear()
    events.QUEUE_MAX = 1000
    events.NOTIFY = None
    with LOCK:
        del CALLS[:]
    FLAKY["fail"] = 0
    for f in glob.glob(os.path.join(_STATE, "data", "rules.json*")) + [os.path.join(_STATE, "data", "rules_runs.json"),
                                                                     todos.TODOS_FILE, work_records.WORK_RECORDS_FILE,
                                                                     calhub._sent_file(), calhub._emitted_file()]:
        try:
            os.remove(f)
        except FileNotFoundError:
            pass
    rules._cache.update(sig=None, rules=[])


def _calls(name=None):
    with LOCK:
        return [c for c in CALLS if name is None or c[0] == name]


def _rule(**kw):
    r = {"name": "测试规则", "event": "evtest.ping", "conditions": [],
         "actions": [{"capability": "evtest.record", "args": {"text": "n={{payload.n}}"}}], "cooldown": 0, "hourly_limit": 30}
    r.update(kw)
    return rules.create(r)


def _ping(**payload):
    key = payload.pop("_key", None)
    eid = payload.pop("_id", None)
    return events.emit("pack:" + PID, "evtest.ping", payload, dedupe_key=key, event_id=eid)


def _log():
    try:
        with open(os.path.join(_STATE, "data", "events.log"), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return ""


# ====================================================================== 声明与 emit
class DeclareEmitTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def test_declare_rules(self):
        self.assertEqual(events.get("evtest.ping")["provider"], PID)
        for bad in ("Bad.Name", "single", "a.b.c.d", "x." + "y" * 70, "1a.b"):
            with self.assertRaises(ValueError, msg=bad):
                events.declare(bad, {})
        with self.assertRaises(ValueError):
            events.declare("evtest.ping", {}, provider="other")          # 重名不覆盖
        self.assertEqual(events.get("evtest.ping")["provider"], PID)
        with self.assertRaises(ValueError):
            events.declare("evtest.obj", {"o": {"type": "object"}})      # 字段类型只认标量和字符串数组
        with self.assertRaises(ValueError):
            events.declare("evtest.arr", {"a": {"type": "array", "items": "integer"}})
        with self.assertRaises(ValueError):
            events.declare("evtest.smp", {"n": {"type": "integer"}}, sample={"n": "abc"})
        self.assertIsNone(events.get("evtest.obj"))
        names = [e["name"] for e in events.api_list()["events"]]
        for n in ("work_record.saved", "calendar.due", "todos.completed", "evtest.ping"):
            self.assertIn(n, names)
        self.assertNotIn("handler", json.dumps(events.api_list()))

    def test_emit_rejects_and_never_raises(self):
        self.assertIsNone(events.emit("pack:" + PID, "evtest.nope", {}))                 # 未声明
        self.assertIsNone(events.emit("pack:other", "evtest.ping", {"n": 1}))           # 不是声明它的包
        self.assertIsNone(events.emit("core", "evtest.ping", {"n": 1}))
        self.assertIsNone(_ping(n="abc"))                                                # 类型不对
        self.assertIsNone(_ping(zzz=1))                                                  # 不认识的字段
        self.assertIsNone(_ping(tag="x" * 51))                                           # 超长
        self.assertIsNone(events.emit("pack:" + PID, "evtest.ping", {1, 2}))           # 不是对象
        self.assertIsNone(events.emit("pack:" + PID, "evtest.ping", {"n": 1}, event_id="坏 id"))
        self.assertIsNone(events.emit(None, None, None))
        events.PAYLOAD_MAX = 100
        try:
            self.assertIsNone(_ping(name="长" * 60))                                     # 序列化后超过 PAYLOAD_MAX
        finally:
            events.PAYLOAD_MAX = 8192
        orig = caps.validate
        caps.validate = lambda *a: (_ for _ in ()).throw(RuntimeError("炸了"))
        try:
            self.assertIsNone(_ping(n=1))                                                # 内部出错也不抛
        finally:
            caps.validate = orig
        self.assertEqual(events.runs()["queue"], 0)
        self.assertIn("reject", _log())
        eid = _ping(n=1, tag="ok")
        self.assertTrue(eid.startswith("ev-"))
        self.assertEqual(events.runs()["queue"], 1)

    def test_dedupe_by_event_id(self):
        _rule()
        self.assertEqual(_ping(n=1, _id="ev-same"), "ev-same")
        self.assertIsNone(_ping(n=2, _id="ev-same"))
        events.process_now()
        self.assertEqual(len(_calls("evtest.record")), 1)
        self.assertEqual(events.runs()["counters"]["dropped_dup"], 1)

    def test_queue_full_drops_oldest(self):
        events.QUEUE_MAX = 3
        ids = [_ping(n=i) for i in range(5)]
        self.assertTrue(all(ids))
        with events._cv:
            left = [e["id"] for e in events._queue]
        self.assertEqual(left, ids[2:])
        self.assertEqual(events.runs()["counters"]["dropped_full"], 2)
        self.assertIn("drop-full", _log())

    def test_emit_does_not_block_while_action_is_slow(self):
        _rule(actions=[{"capability": "evtest.slow", "args": {}}])
        events.start()
        _ping(n=1)
        time.sleep(0.1)                 # 工作线程正在执行慢动作
        t0 = time.monotonic()
        for i in range(50):
            _ping(n=i + 2, _key="k%d" % i)
        self.assertLess(time.monotonic() - t0, 0.3)
        self.assertTrue(events.stop())


# ====================================================================== 条件与模板
class ConditionTemplateTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def _m(self, conds, payload):
        r = rules.normalize({"name": "x", "event": "evtest.ping", "conditions": conds,
                             "actions": [{"capability": "evtest.record", "args": {}}]})
        return rules.match(r, payload)[0]

    def test_every_operator(self):
        p = {"n": 5, "tag": "Alpha 项目", "flag": True, "price": 3.5, "tags": ["华东", "急"]}
        cases = [
            ({"field": "n", "op": "==", "value": 5}, True), ({"field": "n", "op": "==", "value": "5"}, True),
            ({"field": "n", "op": "==", "value": 6}, False), ({"field": "n", "op": "!=", "value": 6}, True),
            ({"field": "n", "op": "!=", "value": 5}, False), ({"field": "n", "op": ">", "value": 4}, True),
            ({"field": "n", "op": ">", "value": 5}, False), ({"field": "n", "op": ">=", "value": 5}, True),
            ({"field": "n", "op": "<", "value": 5}, False), ({"field": "n", "op": "<=", "value": 5}, True),
            ({"field": "price", "op": ">=", "value": 3.5}, True), ({"field": "price", "op": "<", "value": "3.4"}, False),
            ({"field": "tag", "op": "contains", "value": "alpha"}, True), ({"field": "tag", "op": "contains", "value": "Beta"}, False),
            ({"field": "tags", "op": "contains", "value": "华东"}, True), ({"field": "tags", "op": "contains", "value": "华"}, False),
            ({"field": "tag", "op": "in", "value": ["Alpha 项目", "Beta"]}, True), ({"field": "tag", "op": "in", "value": "Beta, Gamma"}, False),
            ({"field": "n", "op": "in", "value": "1,5，9"}, True), ({"field": "flag", "op": "==", "value": True}, True),
            ({"field": "flag", "op": "==", "value": "false"}, False), ({"field": "flag", "op": "!=", "value": False}, True),
            ({"field": "payload.n", "op": "==", "value": 5}, True),
        ]
        for c, want in cases:
            self.assertEqual(self._m([c], p), want, c)
        self.assertTrue(self._m([cases[0][0], cases[4 + 1][0]], p))          # AND
        self.assertFalse(self._m([cases[0][0], cases[2][0]], p))

    def test_missing_field_never_matches(self):
        for op, v in (("==", 1), ("!=", 1), (">", 0), ("<", 99), ("in", [1])):
            self.assertFalse(self._m([{"field": "n", "op": op, "value": v}], {"tag": "x"}), op)
        self.assertFalse(self._m([{"field": "tag", "op": "contains", "value": "x"}], {"n": 1}))
        ok, det = rules.match(rules.normalize({"name": "x", "event": "evtest.ping",
                                               "conditions": [{"field": "n", "op": "!=", "value": 1}],
                                               "actions": [{"capability": "evtest.record", "args": {}}]}), {})
        self.assertEqual((ok, det[0]["why"], det[0]["actual"]), (False, "缺字段", None))

    def test_bad_conditions_rejected(self):
        base = {"name": "x", "event": "evtest.ping", "actions": [{"capability": "evtest.record", "args": {}}]}
        for c in ({"field": "nope", "op": "==", "value": 1}, {"field": "n", "op": "=~", "value": 1},
                  {"field": "tag", "op": ">", "value": 1}, {"field": "n", "op": "contains", "value": "1"},
                  {"field": "flag", "op": "in", "value": [True]}, {"field": "n", "op": "==", "value": "abc"},
                  {"field": "n", "op": "in", "value": []}, {"field": "n", "op": "in", "value": list(range(21))},
                  {"field": "n.x", "op": "==", "value": 1}, {"field": "__class__", "op": "==", "value": 1},
                  {"field": "n", "op": "==", "value": None}, {"field": "tag", "op": "contains", "value": "x" * 201}, "x"):
            with self.assertRaises(ValueError, msg=c):
                rules.normalize(dict(base, conditions=[c]))
        with self.assertRaises(ValueError):
            rules.normalize(dict(base, conditions=[{"field": "n", "op": "==", "value": 1}] * 11))

    def test_template_render_and_injection(self):
        act = {"capability": "evtest.record", "args": {"text": "名:{{payload.name}}", "n": "{{ payload.n }}", "on": "{{payload.flag}}"}}
        r = rules.normalize({"name": "x", "event": "evtest.ping", "actions": [act]})
        cap = caps.get("evtest.record")
        out = rules.render_args(r["actions"][0], {"name": "{{payload.secret}}<b>", "n": 7, "flag": False}, cap)
        self.assertEqual(out, {"text": "名:{{payload.secret}}<b>"[:19] + "…", "n": 7, "on": False})
        out = rules.render_args(r["actions"][0], {"name": "短", "n": 7}, cap)
        self.assertEqual(out, {"text": "名:短", "n": 7})                  # 缺字段 → 空 / 不传
        self.assertEqual(rules.render_value("{{payload.price}}/{{payload.tags}}", {"price": 3.25, "tags": ["a", "b"]}), "3.25/a、b")
        base = {"name": "x", "event": "evtest.ping"}
        for bad in ("{{__import__('os').system('id')}}", "{{ payload.n | upper }}", "{{payload.nope}}", "{{ n }}",
                    "{{payload.n}", "a }} b", "{{payload.n.x}}", "{{{{payload.n}}}}", "{{payload.__class__}}", "x" * 1001):
            with self.assertRaises(ValueError, msg=bad):
                rules.normalize(dict(base, actions=[{"capability": "evtest.need", "args": {"text": bad}}]))

    def test_action_checks(self):
        base = {"name": "x", "event": "evtest.ping"}
        for a in ({"capability": "evtest.read", "args": {}}, {"capability": "evtest.high", "args": {}},
                  {"capability": "evtest.ask", "args": {}},
                  {"capability": "evtest.noopt", "args": {}}, {"capability": "nobody.x", "args": {}},
                  {"capability": "rules.propose", "args": {}}, {"capability": "evtest.need", "args": {}},
                  {"capability": "evtest.record", "args": {"zzz": 1}}, {"capability": "evtest.record", "args": {"n": "abc"}},
                  {"capability": "evtest.record", "args": {"text": ["x"]}}, {"capability": "notes.create", "args": {}}):
            with self.assertRaises(ValueError, msg=a):
                rules.normalize(dict(base, actions=[a]))
        with self.assertRaises(ValueError):
            rules.normalize(dict(base, actions=[]))
        with self.assertRaises(ValueError):
            rules.normalize(dict(base, actions=[{"capability": "evtest.record", "args": {}}] * 6))
        for k, v in (("cooldown", -1), ("cooldown", 86401), ("hourly_limit", 0), ("hourly_limit", 1001), ("cooldown", True),
                     ("name", ""), ("name", "名" * 41), ("event", "nope.x")):
            with self.assertRaises(ValueError, msg=(k, v)):
                rules.normalize(dict(base, actions=[{"capability": "evtest.record", "args": {}}], **{k: v}))
        names = [a["name"] for a in rules.action_caps()]
        self.assertIn("todos.create", names)
        self.assertIn("notify.push", names)
        self.assertIn("agent.handoff", names)
        for n in ("evtest.read", "evtest.high", "evtest.ask", "evtest.noopt", "rules.propose", "notes.create", "files.save_version"):
            self.assertNotIn(n, names)


# ====================================================================== 投递
class BusTest(unittest.TestCase):
    def setUp(self):
        _reset()
        events.start()

    def tearDown(self):
        self.assertTrue(events.stop())

    def test_fire_cooldown_and_dedupe_key(self):
        r = _rule(cooldown=600, conditions=[{"field": "n", "op": ">", "value": 0}])
        _ping(n=1, _key="obj-1")
        _ping(n=2, _key="obj-1")       # 同一对象冷却中
        _ping(n=3, _key="obj-2")
        _ping(n=0, _key="obj-3")       # 条件不满足
        self.assertTrue(events.drain())
        got = _calls("evtest.record")
        self.assertEqual([c[1]["text"] for c in got], ["n=1", "n=3"])
        self.assertEqual(got[0][2], "rule:" + r["id"])
        st = events.stats()[r["id"]]
        self.assertEqual((st["fires"], st["errors"]), (2, 0))
        self.assertIn("cooldown", _log())
        runs = events.runs()["runs"]
        self.assertEqual([x["status"] for x in runs], ["ok", "ok"])
        events.stop()
        with open(os.path.join(_STATE, "data", "rules_runs.json"), encoding="utf-8") as f:
            disk = json.load(f)
        self.assertEqual(len(disk["runs"]), 2)
        self.assertEqual(oct(os.stat(os.path.join(_STATE, "data", "rules_runs.json")).st_mode & 0o777), "0o600")

    def test_hourly_limit_pauses_and_notifies(self):
        sent = []
        events.NOTIFY = lambda *a: sent.append(a)
        r = _rule(hourly_limit=3)
        for i in range(6):
            _ping(n=i)
        self.assertTrue(events.drain())
        time.sleep(0.1)
        self.assertEqual(len(_calls("evtest.record")), 3)
        cur = rules.get_rule(r["id"])
        self.assertEqual((cur["enabled"], cur["paused"]), (False, "hourly_limit"))
        self.assertEqual(len(sent), 1)
        self.assertIn("联动规则已暂停", sent[0][0])
        self.assertEqual([x["status"] for x in events.runs()["runs"]][0], "paused")
        rules.set_enabled(r["id"], True)            # 用户重新启用：计数从零开始
        self.assertEqual(rules.get_rule(r["id"])["paused"], "")
        _ping(n=100)
        self.assertTrue(events.drain())
        self.assertEqual(len(_calls("evtest.record")), 4)

    def test_retry_then_success(self):
        FLAKY["fail"] = 2
        r = _rule(actions=[{"capability": "evtest.flaky", "args": {}}])
        _ping(n=1)
        self.assertTrue(events.drain(5))
        self.assertEqual(len(_calls("evtest.flaky")), 3)
        self.assertEqual([x["status"] for x in reversed(events.runs()["runs"])], ["retry", "retry", "ok"])
        self.assertEqual(events.stats()[r["id"]]["errors"], 0)
        self.assertEqual(events.runs()["dead"], [])

    def test_retry_exhausted_goes_dead(self):
        FLAKY["fail"] = 99
        r = _rule(actions=[{"capability": "evtest.flaky", "args": {}}])
        _ping(n=1)
        self.assertTrue(events.drain(5))
        self.assertEqual(len(_calls("evtest.flaky")), 4)           # 1 次 + 重试 3 次
        dead = events.runs()["dead"]
        self.assertEqual(len(dead), 1)
        self.assertEqual((dead[0]["attempts"], dead[0]["code"], dead[0]["capability"]), (4, 500, "evtest.flaky"))
        self.assertEqual(events.stats()[r["id"]]["errors"], 1)

    def test_4xx_not_retried_and_other_rules_unaffected(self):
        bad = _rule(name="坏的", actions=[{"capability": "evtest.reject", "args": {}}])
        good = _rule(name="好的")
        _ping(n=1)
        self.assertTrue(events.drain())
        self.assertEqual(len(_calls("evtest.reject")), 1)
        self.assertEqual(len(_calls("evtest.record")), 1)
        dead = events.runs()["dead"]
        self.assertEqual((len(dead), dead[0]["rule"], dead[0]["attempts"], dead[0]["code"]), (1, bad["id"], 1, 400))
        self.assertEqual(events.stats()[good["id"]]["errors"], 0)

    def test_action_independent_in_one_rule(self):
        _rule(actions=[{"capability": "evtest.reject", "args": {}}, {"capability": "evtest.record", "args": {"text": "第二个"}}])
        _ping(n=1)
        self.assertTrue(events.drain())
        self.assertEqual([c[1]["text"] for c in _calls("evtest.record")], ["第二个"])

    def test_loop_a_b_a_is_cut(self):
        _rule(name="A", actions=[{"capability": "evtest.emit_pong", "args": {"n": "{{payload.n}}"}}])
        _rule(name="B", event="evtest.pong", actions=[{"capability": "evtest.emit_ping", "args": {"n": "{{payload.n}}"}}])
        _ping(n=0)
        self.assertTrue(events.drain(5))
        time.sleep(0.2)
        self.assertTrue(events.drain(5))
        self.assertEqual([c[1]["n"] for c in _calls("emit->evtest.pong")], [0, 2])
        self.assertEqual([c[1]["n"] for c in _calls("emit->evtest.ping")], [1, 3])
        self.assertEqual(events.runs()["counters"]["dropped_depth"], 1)
        self.assertIn("drop-depth", _log())

    def test_rule_caller_only_inside_bus(self):
        r = _rule()
        code, out = caps.call("rule:" + r["id"], "evtest.record", {"text": "冒用"})
        self.assertEqual((code, out["error"]), (403, "forbidden"))
        self.assertEqual(_calls(), [])

    def test_ask_action_cannot_be_enabled_or_run(self):
        cap = caps.get("evtest.record")
        old_ask = cap.get("ask")
        try:
            disabled = _rule(name="待启用", enabled=False)
            active = _rule(name="运行时拦截")
            cap["ask"] = "delete"
            with self.assertRaisesRegex(ValueError, "每次都要问你"):
                rules.set_enabled(disabled["id"], True)

            _ping(n=1)
            self.assertTrue(events.drain())
            self.assertEqual(_calls("evtest.record"), [])
            dead = events.runs()["dead"]
            self.assertEqual(len(dead), 1)
            self.assertEqual(dead[0]["code"], 409)
            self.assertIn("每次都要问你", dead[0]["msg"])
            self.assertEqual(dead[0]["rule"], active["id"])
            self.assertIn("每次都要问你", _log())
        finally:
            if old_ask is None:
                cap.pop("ask", None)
            else:
                cap["ask"] = old_ask

    def test_retry_cancelled_when_rule_disabled(self):
        events.RETRY_DELAYS = (0.4, 0.05, 0.05)
        try:
            FLAKY["fail"] = 99
            r = _rule(actions=[{"capability": "evtest.flaky", "args": {}}])
            _ping(n=1)
            time.sleep(0.15)
            rules.set_enabled(r["id"], False)
            self.assertTrue(events.drain(5))
            self.assertEqual(len(_calls("evtest.flaky")), 1)
            self.assertEqual(events.runs()["runs"][0]["status"], "cancelled")
        finally:
            events.RETRY_DELAYS = (0.05, 0.05, 0.05)


# ====================================================================== 存储
class StorageTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def _path(self):
        return os.path.join(_STATE, "data", "rules.json")

    def test_corrupt_file_is_backed_up_and_treated_empty(self):
        os.makedirs(os.path.dirname(self._path()), exist_ok=True)
        with open(self._path(), "w") as f:
            f.write("{坏的 json")
        self.assertEqual(rules.all_rules(), [])
        self.assertEqual(rules.all_rules(), [])
        backups = glob.glob(self._path() + ".bad-*")
        self.assertEqual(len(backups), 1)                       # 同一份坏文件只备份一次
        with open(backups[0]) as f:
            self.assertEqual(f.read(), "{坏的 json")
        r = _rule()
        self.assertEqual([x["id"] for x in rules.all_rules()], [r["id"]])

    def test_bad_single_rule_dropped_with_backup(self):
        good = _rule(name="好")
        with open(self._path(), encoding="utf-8") as f:
            d = json.load(f)
        d["rules"].append({"id": "r-zzzz", "name": "坏"})
        d["rules"].append({"id": "r-12345678", "name": "也坏", "event": "x", "conditions": "x", "actions": []})
        with open(self._path(), "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.assertEqual([x["id"] for x in rules.all_rules()], [good["id"]])
        self.assertEqual(len(glob.glob(self._path() + ".bad-*")), 1)
        self.assertEqual(oct(os.stat(self._path()).st_mode & 0o777), "0o600")

    def test_limits(self):
        rows = [dict(id="r-%08x" % i, name="规则%d" % i, enabled=False, event="evtest.ping", conditions=[],
                     actions=[{"capability": "evtest.record", "args": {}, "mode": "write"}], cooldown=0, hourly_limit=30,
                     created_by="user", created_at=1, updated_at=1, paused="") for i in range(rules.RULES_MAX)]
        os.makedirs(os.path.dirname(self._path()), exist_ok=True)
        with open(self._path(), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "rules": rows}, f)
        self.assertEqual(len(rules.all_rules()), rules.RULES_MAX)
        with self.assertRaises(ValueError) as cm:
            _rule()
        self.assertIn("最多 200", str(cm.exception))
        with self.assertRaises(ValueError):
            rules.normalize({"name": "x", "event": "evtest.ping", "actions": [{"capability": "evtest.record",
                                                                               "args": {"text": "x" * 40000}}]})

    def test_concurrent_crud(self):
        made, errs = [], []

        def worker(k):
            try:
                mine = [_rule(name="并发%d-%d" % (k, i))["id"] for i in range(8)]
                for rid in mine[:4]:
                    rules.update(rid, {"name": "改过%d" % k, "event": "evtest.ping",
                                       "actions": [{"capability": "evtest.record", "args": {}}]})
                for rid in mine[4:6]:
                    self.assertTrue(rules.delete(rid))
                rules.set_enabled(mine[6], False)
                made.extend(mine[:4] + mine[6:])
            except Exception as e:   # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=worker, args=(k,)) for k in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errs, [])
        rs = rules.all_rules()
        self.assertEqual(sorted(r["id"] for r in rs), sorted(made))
        self.assertEqual(len(rs), 8 * 6)
        self.assertEqual(sum(1 for r in rs if r["name"].startswith("改过")), 32)
        with open(self._path(), encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["rules"]), 48)


# ====================================================================== Agent
class AgentProposeTest(unittest.TestCase):
    def setUp(self):
        _reset()

    def _prop(self, aid="muse", **kw):
        args = {"name": "Agent 的提议", "event": "evtest.ping", "actions": [{"capability": "evtest.record", "args": {"text": "hi"}}]}
        args.update(kw)
        return caps.call("agent:" + aid, "rules.propose", args)

    def test_propose_defaults_disabled_and_cannot_enable(self):
        code, out = self._prop()
        self.assertEqual(code, 200, out)
        rid = out["rule"]["id"]
        r = rules.get_rule(rid)
        self.assertEqual((r["enabled"], r["created_by"]), (False, "agent:muse"))
        self.assertIn("复述", out["msg"])
        self.assertEqual(self._prop(enabled=True)[0], 400)                      # 没有 enabled 参数
        events.start()
        try:
            _ping(n=1)
            self.assertTrue(events.drain())
            self.assertEqual(_calls(), [])                                      # 没启用不触发
            code, out = self._prop(replace=rid, name="改过的提议")
            self.assertEqual(code, 200, out)
            self.assertFalse(rules.get_rule(rid)["enabled"])
            rules.set_enabled(rid, True)                                       # 用户在页面上点启用
            self.assertEqual(self._prop(replace=rid, name="再改")[0], 403)      # 启用后 Agent 不能再改
            _ping(n=2)
            self.assertTrue(events.drain())
            self.assertEqual(len(_calls("evtest.record")), 1)
        finally:
            events.stop()
        names = [t.get("capability") for t in plugintools.tools("muse")["tools"]]
        self.assertIn("rules.propose", names)
        self.assertIn("rules.catalog", names)
        self.assertNotIn("notify.push", names)
        self.assertEqual(caps.call("agent:muse", "notify.push", {"title": "冒充"})[0], 403)
        self.assertEqual(caps.call("agent:muse", "agent.handoff", {"agent": "main", "text": "冒充用户"})[0], 403)

    def test_agent_cannot_touch_user_rules_or_others(self):
        user_rule = _rule()
        code, out = self._prop(replace=user_rule["id"])
        self.assertEqual(code, 403, out)
        code, out = self._prop("muse")
        self.assertEqual(self._prop("other", replace=out["rule"]["id"])[0], 403)
        self.assertEqual(caps.call("pack:notes", "rules.propose", {"name": "x", "event": "evtest.ping",
                                                                    "actions": []})[0], 403)   # 包调 write 要授权
        self.assertEqual(self._prop(event="nope.x")[0], 400)
        code, out = caps.call("agent:muse", "rules.catalog", {})
        self.assertEqual(code, 200)
        self.assertIn("evtest.ping", [e["name"] for e in out["events"]])

    def test_pending_cap(self):
        for i in range(rules.AGENT_PENDING_MAX):
            self.assertEqual(self._prop(name="提议%d" % i)[0], 200)
        self.assertEqual(self._prop(name="太多了")[0], 400)


# ====================================================================== 接口
def _start_server():
    app.AUTH["is_default"] = False
    token = "rules-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start_server()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _reset()

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        h = {}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        if body is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        conn.request(method, path, json.dumps(body) if body is not None else None, h)
        r = conn.getresponse()
        raw = r.read().decode("utf-8", "replace")
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def test_auth_xwb_origin(self):
        for path in ("/api/rules", "/api/rules/runs", "/api/events"):
            self.assertEqual(self.req("GET", path, auth=False)[0], 401, path)
            self.assertEqual(self.req("GET", path, xwb=False)[0], 403, path)
        body = {"op": "create", "rule": {"name": "x", "event": "evtest.ping", "actions": [{"capability": "evtest.record", "args": {}}]}}
        for path in ("/api/rules", "/api/rules/test"):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401)
            self.assertEqual(self.req("POST", path, body, xwb=False)[0], 403)
            self.assertEqual(self.req("POST", path, body, headers={"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(self.req("POST", path, body, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(rules.all_rules(), [])

    def test_crud_api(self):
        st, d = self.req("GET", "/api/rules")
        self.assertEqual(st, 200)
        self.assertEqual(len(d["templates"]), 3)
        self.assertIn("todos.create", [a["name"] for a in d["actions"]])
        self.assertEqual(d["limits"]["rules"], 200)
        rule = {"name": "接口建的", "event": "evtest.ping", "conditions": [{"field": "n", "op": ">=", "value": "2"}],
                "actions": [{"capability": "evtest.record", "args": {"text": "{{payload.tag}}"}}], "cooldown": "60", "hourly_limit": 5}
        st, d = self.req("POST", "/api/rules", {"op": "create", "rule": rule})
        self.assertEqual(st, 200, d)
        rid = d["rule"]["id"]
        self.assertEqual((d["rule"]["enabled"], d["rule"]["cooldown"], d["rule"]["conditions"][0]["value"]), (True, 60, 2))
        self.assertEqual(d["rule"]["actions"][0]["mode"], "write")
        st, d = self.req("POST", "/api/rules", {"op": "disable", "id": rid})
        self.assertFalse(d["rule"]["enabled"])
        st, d = self.req("POST", "/api/rules", {"op": "update", "id": rid, "rule": dict(rule, name="改名", enabled=True)})
        self.assertEqual((st, d["rule"]["name"], d["rule"]["enabled"]), (200, "改名", True))
        for bad in ({"op": "x"}, {"op": "update", "id": "../x"}, {"op": "create", "rule": "x"}, [],
                    {"op": "create", "rule": dict(rule, name="")}, {"op": "update", "id": rid, "rule": dict(rule, event="nope.x")}):
            self.assertEqual(self.req("POST", "/api/rules", bad)[0], 400, bad)
        self.assertEqual(self.req("POST", "/api/rules", {"op": "enable", "id": "r-00000000"})[0], 404)
        st, d = self.req("POST", "/api/rules", {"op": "delete", "id": rid})
        self.assertEqual((st, d["rules"]), (200, []))
        st, d = self.req("GET", "/api/events")
        self.assertIn("evtest.ping", [e["name"] for e in d["events"]])
        st, d = self.req("GET", "/api/rules/runs")
        self.assertEqual(st, 200)
        self.assertIn("runs", d)

    def test_dry_run_has_no_side_effects(self):
        r = _rule(conditions=[{"field": "n", "op": ">", "value": 3}],
                  actions=[{"capability": "evtest.record", "args": {"text": "{{payload.tag}}!"}},
                           {"capability": "todos.create", "args": {"title": "{{payload.name}}"}}])
        before = (events.stats(), events.runs()["counters"])
        st, d = self.req("POST", "/api/rules/test", {"rule": r, "payload": {"n": 5, "tag": "Alpha", "name": "建个待办"}})
        self.assertEqual(st, 200, d)
        self.assertTrue(d["matched"])
        self.assertEqual(d["actions"][0]["args"], {"text": "Alpha!"})
        self.assertEqual(d["actions"][1]["args"], {"title": "建个待办"})
        st, d = self.req("POST", "/api/rules/test", {"rule": r, "payload": {"n": 1}})
        self.assertFalse(d["matched"])
        self.assertFalse(d["actions"][1]["ok"])                     # 缺 title：渲染后过不了 schema，如实报
        st, d = self.req("POST", "/api/rules/test", {"rule": r})    # 不给 payload 用事件示例
        self.assertEqual(d["payload"]["tag"], "a")
        self.assertEqual(self.req("POST", "/api/rules/test", {"rule": r, "payload": {"n": "x"}})[0], 400)
        self.assertEqual(self.req("POST", "/api/rules/test", {"rule": dict(r, actions=[])})[0], 400)
        self.assertEqual(_calls(), [])
        self.assertEqual(todos.todos_load(), [])
        self.assertEqual((events.stats(), events.runs()["counters"]), before)
        self.assertEqual(events.runs()["runs"], [])

    def test_page_tab_and_assets(self):
        st, html = self.req("GET", "/?mode=plugins&_wb_player_frame=1")
        self.assertIn('href="/?mode=plugins&amp;view=_rules"', html)
        st, html = self.req("GET", "/?mode=plugins&view=_rules&_wb_player_frame=1")
        self.assertEqual(st, 200)
        self.assertIn('id="rulesApp"', html)
        self.assertIn("rules.js?v=20261203r4", html)
        self.assertIn('class="on" aria-current="page">联动</a>', html)
        for path in ("/static/rules.js?v=20261203r4", "/static/rules.css?v=20261203tc1"):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
            conn.request("GET", path, headers={"Cookie": "wb_sess=" + self.token})
            r = conn.getresponse()
            body = r.read().decode("utf-8")
            conn.close()
            self.assertEqual(r.status, 200, path)
        with open(os.path.join(str(REPO_ROOT), "static", "rules.js"), encoding="utf-8") as f:
            js = f.read()
        for es6 in ("=>", "`", "let ", "const ", "class "):
            self.assertNotIn(es6, js, es6)


# ====================================================================== 模板端到端
class TemplatesE2ETest(unittest.TestCase):
    def setUp(self):
        _reset()
        self.pushed, self.chats = [], []
        self._orig = (webpush.has_subs, webpush.send, handoff.chat_append, handoff.chat_conv_ok)
        webpush.has_subs = lambda: True
        webpush.send = lambda title, body="", url="/", tag="wb", *a, **k: (self.pushed.append((title, body, url, tag)) or [{"ok": True}])
        handoff.chat_append = lambda conv, who, text, meta=None, **k: (self.chats.append((conv, who, text)) or 4242)
        handoff.chat_conv_ok = lambda c: c == "main"
        calhub.PUSH = lambda *a: None
        events.start()

    def tearDown(self):
        events.stop()
        webpush.has_subs, webpush.send, handoff.chat_append, handoff.chat_conv_ok = self._orig
        calhub.PUSH = None

    def _tpl(self, key, **patch):
        t = [x for x in rules.TEMPLATES if x["key"] == key][0]
        r = json.loads(json.dumps(t["rule"]))
        for a in r["actions"]:
            a["args"].update(patch.get(a["capability"], {}))
        return rules.create(r)

    def test_event_template_creates_todo_and_push(self):
        self.assertIsNotNone(events.get("evtest.ping"))
        r = self._tpl("evtest_move")
        _ping(name="样例甲", price=3.44, tag="x", _key="k1001")
        _ping(name="样例乙", price=1.6, tag="x", _key="k1002")      # 不到 3
        _ping(name="样例甲", price=3.44, tag="x", _key="k1001")      # 冷却
        self.assertTrue(events.drain())
        rows = todos.todos_load()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["created_by"], "rule:" + r["id"])
        self.assertEqual((rows[0]["due_date"], rows[0]["priority"]), ("2026-11-28", "high"))
        self.assertIn("样例甲 价格 3.44", rows[0]["title"])
        self.assertEqual(len(self.pushed), 1)                           # 规则的 notify.push；联动建待办本身不另推
        self.assertEqual(self.pushed[0][0], "测试异动：样例甲 3.44")
        self.assertEqual(self.pushed[0][2], "/?mode=plugins")
        q = todos.todos_query("2026-11")
        self.assertEqual(q["todos"][0]["created_by"], "rule:" + r["id"])
        with open(os.path.join(str(REPO_ROOT), "static", "calendar-todos.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertIn("联动建", js)

    def test_work_reminder_eve_template(self):
        r = self._tpl("work_reminder_eve")
        d = date(2026, 7, 20)
        work_records.work_records_save({"work_date": "2026-07-01", "customer_project": "客户甲", "content": "拜访",
                                        "next_step": "电话报价", "reminder_date": d.isoformat()})
        self.assertTrue(events.drain())
        self.assertEqual(self.pushed, [])
        calhub.dispatch(datetime(2026, 7, 19, 8, 59))                   # 还没到提醒时间
        calhub.dispatch(datetime(2026, 7, 19, 9, 0))
        calhub.dispatch(datetime(2026, 7, 19, 9, 0, 30))                # 同一天只发一次
        self.assertTrue(events.drain())
        self.assertEqual(len(self.pushed), 1, self.pushed)
        self.assertEqual(self.pushed[0][:3], ("明天要跟进：跟进：客户甲", "电话报价", "/?mode=records"))
        calhub.dispatch(datetime(2026, 7, 20, 9, 0))                    # 当天：days_before=0，不符合条件
        self.assertTrue(events.drain())
        self.assertEqual(len(self.pushed), 1)
        self.assertEqual(events.stats()[r["id"]]["fires"], 1)

    def test_new_work_record_handoff_template(self):
        self._tpl("work_record_agent", **{"agent.handoff": {"agent": "main"}})
        rec = work_records.work_records_save({"work_date": "2026-07-01", "customer_project": "客户乙", "content": "新客户首访",
                                              "next_step": "寄样"})
        self.assertTrue(events.drain())
        self.assertEqual(len(self.chats), 1)
        conv, who, text = self.chats[0]
        self.assertEqual((conv, who), ("main", "user"))
        self.assertIn("【交给 Agent · 联动规则】", text)
        self.assertIn("新的工作记录（客户乙，2026-07-01）", text)
        self.assertIn('"customer": "客户乙"', text)                      # 事件内容一起发
        self.assertIn("寄样", text)
        work_records.work_records_save(dict(rec, content="改了内容"))   # 修改：created=false，不再交
        self.assertTrue(events.drain())
        self.assertEqual(len(self.chats), 1)
        with open(os.path.join(_STATE, "data", "handoff.log"), encoding="utf-8") as f:
            self.assertIn('"plugin": "rules"', f.read())

    def test_template_needs_agent_choice(self):
        with self.assertRaises(ValueError):
            self._tpl("work_record_agent")          # 没选 Agent：agent 必填

    def test_todo_completed_event(self):
        r = rules.create({"name": "完成就通知", "event": "todos.completed", "conditions": [],
                          "actions": [{"capability": "notify.push", "args": {"title": "完成了：{{payload.title}}"}}]})
        t = todos.todo_save({"title": "回电话"})
        todos.todo_set_done(t["id"], True)
        todos.todo_set_done(t["id"], True)          # 没变化不再发
        self.assertTrue(events.drain())
        self.assertEqual([p[0] for p in self.pushed], ["完成了：回电话"])
        self.assertEqual(events.stats()[r["id"]]["fires"], 1)


class ShutdownTest(unittest.TestCase):
    def test_stop_joins_thread(self):
        _reset()
        events.start()
        events.start()   # 幂等
        self.assertEqual(sum(1 for t in threading.enumerate() if t.name == "wb-events"), 1)
        self.assertTrue(events.stop())
        self.assertFalse(events.running())
        self.assertFalse(any(t.name == "wb-events" and t.is_alive() for t in threading.enumerate()))


# ====================================================================== 浏览器
@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class RulesBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start_server()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _reset()
        events.start()

    def tearDown(self):
        events.stop()

    def _run(self, w, h, mobile, tag):
        base = "http://127.0.0.1:%d" % self.server.server_port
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
                page.on("console", lambda m: errors.append("console: %s" % m.text) if m.type == "error" else None)
                page.goto(base + "/?mode=plugins&view=_rules&_wb_player_frame=1", wait_until="load")
                page.wait_for_selector("#rulesApp .rl-tpl", timeout=10000)
                # 一条 Agent 提议，页面上单独标出并带「启用」
                caps.call("agent:muse", "rules.propose", {"name": "Agent 提议：完成就记一下", "event": "evtest.ping",
                                                          "actions": [{"capability": "evtest.record", "args": {"text": "hi"}}]})
                # 用模板建规则
                page.locator('.rl-tpl[data-tpl="0"]').click()
                page.wait_for_selector(".rl-modal.open .rl-form", timeout=5000)
                self.assertEqual(page.locator(".rl-modal.open .rl-act").count(), 2)
                self.assertEqual(page.locator('.rl-modal.open [data-c="field"]').input_value(), "price")
                # 试运行（用事件示例：+3.44% 命中）
                page.locator(".rl-test summary").click()
                page.locator('[data-e="test"]').click()
                page.wait_for_selector(".rl-testout .rl-good", timeout=5000)
                self.assertIn("样例甲", page.locator(".rl-testout").inner_text())
                self.assertEqual(todos.todos_load(), [])                # 试运行不建待办
                self.assertTrue(page.evaluate("() => document.querySelector('.rl-box').scrollWidth <= document.querySelector('.rl-box').clientWidth + 1"))
                page.wait_for_timeout(400)
                page.screenshot(path="/tmp/rules-edit-%s.png" % tag)
                page.locator('[data-e="save"]').click()
                page.wait_for_selector("#rlList .rl-row", timeout=5000)
                self.assertEqual(len(rules.all_rules()), 2)
                rid = [r for r in rules.all_rules() if r["created_by"] == "user"][0]["id"]
                self.assertTrue(rules.get_rule(rid)["enabled"])
                self.assertEqual(page.locator(".rl-row .rl-enable").count(), 1)    # 页面加载后提议的，下一次刷新列表时出现
                self.assertEqual(page.locator(".rl-badge.ag").count(), 1)
                # 触发一次，执行记录里有
                _ping(name="浏览器测试", price=4.1, tag="b", _key="k9")
                self.assertTrue(events.drain())
                page.locator('[data-a="reload-runs"]').click()
                page.wait_for_selector(".rl-run .rl-st.ok", timeout=5000)
                page.wait_for_function("() => /触发 1 次/.test(document.getElementById('rlList').innerText)", timeout=5000)
                self.assertTrue(page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"))
                page.evaluate("() => window.scrollTo(0, 0)")
                page.wait_for_function("() => { var t = document.getElementById('wbcToast'); return !t || getComputedStyle(t).opacity === '0'; }",
                                       timeout=6000)
                page.wait_for_timeout(200)
                page.screenshot(path="/tmp/rules-list-%s.png" % tag)
                page.evaluate("() => { document.getElementById('rlRuns').scrollIntoView({block:'start'}); window.scrollBy(0, -70); }")
                page.wait_for_timeout(200)
                page.screenshot(path="/tmp/rules-runs-%s.png" % tag)
                # 启停
                sw = page.locator('.rl-row[data-id="%s"] .rl-sw' % rid)
                sw.click()
                page.wait_for_function("id => { var b = document.querySelector('.rl-row[data-id=\"' + id + '\"] .rl-sw'); return b && b.getAttribute('aria-checked') === 'false'; }", arg=rid, timeout=5000)
                self.assertFalse(rules.get_rule(rid)["enabled"])
                page.locator('.rl-row[data-id="%s"] .rl-sw' % rid).click()
                page.wait_for_function("id => { var b = document.querySelector('.rl-row[data-id=\"' + id + '\"] .rl-sw'); return b && b.getAttribute('aria-checked') === 'true'; }", arg=rid, timeout=5000)
                self.assertTrue(rules.get_rule(rid)["enabled"])
                # Agent 提议的「启用」
                page.locator(".rl-row .rl-enable").click()
                page.wait_for_function("() => !document.querySelector('.rl-row .rl-enable')", timeout=5000)
                self.assertTrue(all(r["enabled"] for r in rules.all_rules()))
                # 删除（页面内确认弹窗）
                page.locator('.rl-row[data-id="%s"] [data-a="delete"]' % rid).click()
                page.wait_for_selector('.rl-modal.open [data-m="do-delete"]', timeout=5000)
                page.locator('.rl-modal.open [data-m="do-delete"]').click()
                page.wait_for_function("id => !document.querySelector('.rl-row[data-id=\"' + id + '\"]')", arg=rid, timeout=5000)
                self.assertIsNone(rules.get_rule(rid))
                # 首页待办「联动建」标记
                today = todos.user_now().date().isoformat()
                todos.todo_agent_create("rule:r-0000abcd", {"title": "联动建的待办", "due_date": today})
                page.goto(base + "/?mode=home&_wb_player_frame=1", wait_until="load")
                if not page.locator("#calTable").is_visible():
                    page.locator("#moreH").click(timeout=5000)
                page.locator("#calTable td.cal-pick.today").click()
                page.locator(".cal-todo-rule").first.wait_for(timeout=5000)
                self.assertEqual(page.locator(".cal-todo-rule").first.inner_text(), "联动建")
                self.assertEqual(errors, [])
            finally:
                br.close()

    def test_desktop(self):
        self._run(1280, 900, False, "desktop")

    def test_mobile(self):
        self._run(390, 844, True, "mobile")


if __name__ == "__main__":
    unittest.main()
