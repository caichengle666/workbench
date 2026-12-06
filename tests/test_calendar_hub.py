"""首页日历「日程汇总」（wbcore/calhub.py，2026-11-28）：来源汇总与隔离、接口校验、工作记录联动、随手记启停链接、
9 点通知（触发 / 去重 / 补发 / 跨天不补 / 开关）、并发、Agent 工具、浏览器截图。

用法：python3 -m unittest -v tests.test_calendar_hub（浏览器部分要 Playwright + /usr/bin/chromium；截图 /tmp/cal-hub-*.png）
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
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-calhub-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import calhub, work_records, todos  # noqa: E402
from wbcore.plugins import capabilities, packs as ext, agent_tools as plugintools  # noqa: E402
from wbcore.config import state_path  # noqa: E402
from wbcore.util import user_now  # noqa: E402  服务端的「今天」= 用户设备时区（2026-12-06）
from wbcore import cncal, views_pages  # noqa: E402
from wbcore.cncal import countdown_save  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

FAKE = "caltest"


def _start():
    app.AUTH["is_default"] = False
    token = "calhub-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


def _wr(day, who="ACME 报价", rem=None):
    return work_records.work_records_save({"work_date": day, "customer_project": who, "content": "跟进内容",
                                           "next_step": "电话确认", "reminder_date": rem or ""})


def _clear_data():
    for f in (work_records.WORK_RECORDS_FILE, todos.TODOS_FILE, calhub._sent_file(), calhub._conf_file(), cncal._cd_file()):
        try:
            os.remove(f)
        except FileNotFoundError:
            pass


class _FakeReg(object):
    """包一层真实的 Registrar：calendar(fn(start, end)) 用 r.capability("calendar.source.<id>") 登记日程来源。"""

    def __init__(self, r):
        self.r = r
        self.n = 0

    def calendar(self, fn, name=None, color=None):
        self.n += 1
        sid = FAKE if self.n == 1 else "%s_%d" % (FAKE, self.n)
        self.r.capability("calendar.source." + sid,
                          lambda a, c: fn(date.fromisoformat(a["from"]), date.fromisoformat(a["to"])),
                          label=name or "", meta={"color": color or ""}, agent=False)

    def capability(self, *a, **k):
        return self.r.capability(*a, **k)


class _FakePack(object):
    """临时登记一个第一方包，用真实的 Registrar.capability 挂来源 / 能力。"""

    def __enter__(self):
        ext.PACKS[FAKE] = {"id": FAKE, "manifest": {"name": "测试包"}, "module": None, "error": "", "order": 99}
        ext.set_enabled(FAKE, True)
        self.r = _FakeReg(ext.Registrar(FAKE))
        return self.r

    def __exit__(self, *a):
        capabilities.unregister_provider(FAKE)
        ext.PACKS.pop(FAKE, None)
        ext._enabled_cache["map"] = None


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _clear_data()
        calhub.PUSH = None
        ext.set_enabled("notes", False)

    def tearDown(self):
        calhub.PUSH = None

    def req(self, method, path, body=None, auth=True, xwb=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        h = {}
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

    def events(self, frm, to):
        st, d = self.req("GET", "/api/calendar/events?from=%s&to=%s" % (frm, to), xwb=False)
        self.assertEqual(st, 200, d)
        return d


class HubApiTest(_Base):
    def test_aggregate_sources_and_sorting(self):
        _wr("2026-03-01", "客户甲", "2026-03-10")
        todos.todo_save({"title": "交样品", "due_date": "2026-03-05", "due_time": "14:00"})
        countdown_save({"hidden": [], "items": [{"name": "展会", "date": "2026-03-20"}]})
        with _FakePack() as r:
            r.calendar(lambda s, e: [{"id": "x1", "date": "2026-03-07", "time": "08:30", "title": "装置检修", "kind": "overhaul",
                                      "url": "/?mode=x&id=1", "color": "#2563eb", "notify": True, "desc": "说明"},
                                     {"id": "x2", "date": "2026-04-01", "title": "范围外"}], name="检修")
            d = self.events("2026-03-01", "2026-03-31")
        srcs = {s["id"]: s for s in d["sources"]}
        self.assertEqual(set(srcs), {"work_records", "todos", "countdown", FAKE})
        self.assertTrue(all(s["ok"] for s in d["sources"]))
        self.assertEqual(srcs[FAKE]["name"], "检修")
        self.assertEqual([e["date"] for e in d["events"]], ["2026-03-05", "2026-03-07", "2026-03-10", "2026-03-20"])
        ev = {e["source"]: e for e in d["events"]}
        self.assertEqual(ev[FAKE]["url"], "/?mode=x&id=1")
        self.assertTrue(ev[FAKE]["notify"])
        self.assertEqual(ev["todos"]["time"], "14:00")
        self.assertFalse(ev["todos"]["notify"])
        self.assertTrue(ev["work_records"]["notify"])
        self.assertEqual(ev["work_records"]["title"], "跟进：客户甲")
        self.assertEqual(ev["countdown"]["title"], "展会")

    def test_failing_and_slow_sources_are_isolated(self):
        _wr("2026-03-01", "客户乙", "2026-03-02")
        old = calhub.SOURCE_TIMEOUT
        calhub.SOURCE_TIMEOUT = 0.5
        try:
            with _FakePack() as r:
                def boom(s, e):
                    raise RuntimeError("坏了")

                def slow(s, e):
                    time.sleep(3)
                    return [{"id": "s", "date": "2026-03-02", "title": "慢"}]
                r.calendar(boom)
                r.calendar(slow)
                r.calendar(lambda s, e: "不是列表")
                t0 = time.monotonic()
                d = self.events("2026-03-01", "2026-03-31")
                self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            calhub.SOURCE_TIMEOUT = old
        srcs = {s["id"]: s for s in d["sources"]}
        self.assertFalse(srcs[FAKE]["ok"])
        self.assertEqual(srcs[FAKE]["error"], "出错")
        self.assertFalse(srcs[FAKE + "_2"]["ok"])
        self.assertEqual(srcs[FAKE + "_2"]["error"], "超时")
        self.assertTrue(srcs[FAKE + "_3"]["ok"])
        self.assertEqual(srcs[FAKE + "_3"]["count"], 0)
        self.assertEqual([e["title"] for e in d["events"]], ["跟进：客户乙"])

    def test_invalid_range(self):
        for qs in ("", "from=2026-03-01", "from=2026-3-1&to=2026-03-02", "from=2026-03-05&to=2026-03-01",
                   "from=2026-01-01&to=2027-12-31", "from=1900-12-31&to=1901-01-02", "from=x&to=y",
                   "from=2026-02-30&to=2026-03-01"):
            st, d = self.req("GET", "/api/calendar/events?" + qs, xwb=False)
            self.assertEqual(st, 400, qs)
            self.assertFalse(d["ok"])
            self.assertTrue(d["msg"])

    def test_requires_login(self):
        st, d = self.req("GET", "/api/calendar/events?from=2026-03-01&to=2026-03-31", auth=False, xwb=False)
        self.assertEqual(st, 401)
        self.assertNotIn("events", d)
        st, _ = self.req("POST", "/api/calendar/notify", {"on": False}, auth=False)
        self.assertEqual(st, 401)

    def test_cross_origin_and_bad_fields_rejected(self):
        bad = ["https://evil.example/x", "//evil.example/x", "javascript:alert(1)", "/\\evil.example", "/a b",
               "/x\nSet-Cookie:1", "data:text/html,1", "", None, 5]
        with _FakePack() as r:
            r.calendar(lambda s, e: [{"id": "u%d" % i, "date": "2026-03-03", "title": "t%d" % i, "url": u}
                                     for i, u in enumerate(bad)]
                       + [{"id": "ok", "date": "2026-03-03", "title": "好", "url": "/?mode=notes&id=abc", "color": "red",
                           "kind": "BAD KIND", "time": "25:00", "notify": "yes"},
                          {"id": "bad id!", "date": "2026-03-03", "title": "丢"}, {"id": "nod", "date": "2026-13-01", "title": "丢"},
                          {"id": "notitle", "date": "2026-03-03", "title": "   "}, "not a dict"])
            d = self.events("2026-03-01", "2026-03-31")
        evs = {e["id"]: e for e in d["events"]}
        self.assertEqual(len(evs), len(bad) + 1)
        for i in range(len(bad)):
            self.assertEqual(evs["u%d" % i]["url"], "", bad[i])
        ok = evs["ok"]
        self.assertEqual(ok["url"], "/?mode=notes&id=abc")
        self.assertEqual((ok["color"], ok["kind"], ok["time"], ok["notify"]), ("", "event", "", False))
        self.assertEqual(calhub.safe_url("/?mode=home"), "/?mode=home")

    def test_work_record_edit_and_delete_follow(self):
        rec = _wr("2026-05-01", "客户丙", "2026-05-10")
        d = self.events("2026-05-01", "2026-05-31")
        self.assertEqual([e["date"] for e in d["events"]], ["2026-05-10"])
        rec2 = dict(rec, reminder_date="2026-05-20")
        work_records.work_records_save(rec2)
        d = self.events("2026-05-01", "2026-05-31")
        self.assertEqual([(e["date"], e["id"]) for e in d["events"]], [("2026-05-20", "wr-" + rec["id"])])
        work_records.work_records_save(dict(rec2, reminder_date=""))
        self.assertEqual(self.events("2026-05-01", "2026-05-31")["events"], [])
        work_records.work_records_save(rec2)
        work_records.work_records_delete(rec["id"])
        self.assertEqual(self.events("2026-05-01", "2026-05-31")["events"], [])

    def test_links_follow_notes_enabled(self):
        rec = _wr("2026-05-01", "客户丁", "2026-05-11")
        ext.set_enabled("notes", True)
        try:
            ev = self.events("2026-05-01", "2026-05-31")["events"][0]
            self.assertEqual(ev["url"], "/?mode=notes&cat=work&id=wr-" + rec["id"])
            st, html = self.req("GET", "/?mode=notes&cat=work&id=wr-%s&_wb_player_frame=1" % rec["id"], xwb=False)
            self.assertEqual(st, 200)
            self.assertIn('data-focus="wr-%s"' % rec["id"], html)
        finally:
            ext.set_enabled("notes", False)
        ev = self.events("2026-05-01", "2026-05-31")["events"][0]
        self.assertEqual(ev["url"], "/?mode=records")
        st, html = self.req("GET", "/?mode=records&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)

    def test_concurrent_requests(self):
        for i in range(20):
            _wr("2026-06-01", "客户%d" % i, "2026-06-%02d" % (i + 1))
        res, errs = [], []

        def go():
            try:
                res.append(len(self.events("2026-06-01", "2026-06-30")["events"]))
            except Exception as e:   # noqa: BLE001
                errs.append(e)
        ts = [threading.Thread(target=go) for _ in range(12)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        self.assertEqual(errs, [])
        self.assertEqual(res, [20] * 12)

    def test_home_markup_and_assets(self):
        st, html = self.req("GET", "/?mode=home&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)
        for s in ('id="calHubList"', 'id="calHubLegend"', "/static/calendar-hub.js?v=20261202ch4",
                  "/static/calendar-hub.css?v=20261128ch1", "/static/calendar-todos.js?v=20261206ct14", 'id="calTodoList"'):
            self.assertIn(s, html)
        for path in ("/static/calendar-hub.js", "/static/calendar-hub.css"):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
            conn.request("GET", path + "?v=1")
            r = conn.getresponse()
            r.read()
            conn.close()
            self.assertEqual(r.status, 200, path)

    def test_agent_tool(self):
        today = user_now().date()
        _wr(today.isoformat(), "客户戊", (today + timedelta(days=2)).isoformat())
        _wr(today.isoformat(), "客户己", (today + timedelta(days=30)).isoformat())
        rows = plugintools.tools("main")["tools"]
        t = next(x for x in rows if x["plugin"] == "calendar" and x["action"] == "list")
        self.assertFalse(t["write"])
        self.assertFalse(t["needs_confirm"])
        self.assertEqual(t["plugin_name"], "日程")
        code, out = plugintools.call("main", {"plugin": "calendar", "action": "list", "params": {}})
        self.assertEqual(code, 200)
        self.assertEqual([e["title"] for e in out["events"]], ["跟进：客户戊"])
        self.assertEqual(out["to"], (today + timedelta(days=6)).isoformat())
        code, out = plugintools.call("main", {"plugin": "calendar", "action": "list",
                                              "params": {"from": today.isoformat(), "to": (today + timedelta(days=40)).isoformat()}})
        self.assertEqual(len(out["events"]), 2)
        code, out = plugintools.call("main", {"plugin": "calendar", "action": "list", "params": {"from": "坏"}})
        self.assertEqual(code, 400)

    def test_notify_conf_api(self):
        st, d = self.req("GET", "/api/calendar/notify", xwb=False)
        self.assertEqual((st, d["conf"]), (200, {"on": True, "time": "09:00"}))
        st, d = self.req("POST", "/api/calendar/notify", {"on": False, "time": "08:15"})
        self.assertEqual((st, d["conf"]), (200, {"on": False, "time": "08:15"}))
        for bad in ({"time": "24:00"}, {"time": "8:15"}, {"on": "no"}):
            st, d = self.req("POST", "/api/calendar/notify", bad)
            self.assertEqual(st, 400, bad)
        st, _ = self.req("POST", "/api/calendar/notify", {"on": True}, xwb=False)
        self.assertEqual(st, 403)
        self.assertEqual(calhub.notify_conf(), {"on": False, "time": "08:15"})
        st, html = self.req("GET", "/?mode=settings&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)
        self.assertIn('id="pu-card"', html)
        self.assertIn("日程提醒通知", views_pages.PUSH_JS)
        self.assertIn("/api/calendar/notify", views_pages.PUSH_JS)
        self.assertEqual(oct(os.stat(calhub._conf_file()).st_mode & 0o777), "0o600")


class NotifyTest(_Base):
    def setUp(self):
        super().setUp()
        self.pushed = []
        calhub.PUSH = lambda title, body, url, tag: self.pushed.append((title, body, url, tag))

    def test_fires_at_nine_once(self):
        rec = _wr("2026-07-01", "客户庚", "2026-07-08")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 8, 8, 59)), 0)
        self.assertEqual(self.pushed, [])
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 8, 9, 0)), 1)
        self.assertEqual(len(self.pushed), 1)
        title, body, url, tag = self.pushed[0]
        self.assertEqual(title, "今日日程：跟进：客户庚")
        self.assertEqual(body, "电话确认")
        self.assertEqual(url, "/?mode=records")
        self.assertEqual(tag, "wb-calendar-2026-07-08")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 8, 9, 0, 30)), 0)
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 8, 18, 0)), 0)
        self.assertEqual(len(self.pushed), 1)
        with open(calhub._sent_file(), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"2026-07-08": ["work_records:wr-" + rec["id"]]})
        self.assertEqual(oct(os.stat(calhub._sent_file()).st_mode & 0o777), "0o600")
        # 当天新增的一项：之后补推它一个，已推过的不再推
        _wr("2026-07-01", "客户辛", "2026-07-08")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 8, 10, 0)), 1)
        self.assertEqual(self.pushed[-1][0], "今日日程：跟进：客户辛")

    def test_missed_nine_catches_up_same_day(self):
        _wr("2026-07-01", "客户壬", "2026-07-09")
        _wr("2026-07-01", "客户癸", "2026-07-09")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 9, 15, 42)), 2)   # 「重启」后第一次
        self.assertEqual(self.pushed[0][0], "今日日程 2 项")
        self.assertIn("· 跟进：客户壬", self.pushed[0][1])
        self.assertEqual(self.pushed[0][2], "/?mode=home")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 9, 23, 59)), 0)

    def test_no_catch_up_next_day(self):
        _wr("2026-07-01", "客户昨", "2026-07-10")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 11, 9, 5)), 0)   # 10 号整天停机：11 号不补
        self.assertEqual(self.pushed, [])
        _wr("2026-07-01", "客户今", "2026-07-11")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 11, 9, 6)), 1)
        self.assertEqual(self.pushed[0][0], "今日日程：跟进：客户今")
        with open(calhub._sent_file(), encoding="utf-8") as f:
            self.assertEqual(list(json.load(f)), ["2026-07-11"])

    def test_switch_off_and_custom_time(self):
        _wr("2026-07-01", "客户关", "2026-07-12")
        calhub.notify_conf_save({"on": False})
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 12, 9, 0)), 0)
        self.assertEqual(self.pushed, [])
        calhub.notify_conf_save({"on": True, "time": "07:30"})
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 12, 7, 29)), 0)
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 12, 7, 30)), 1)

    def test_only_notify_items_and_failing_source(self):
        todos.todo_save({"title": "待办不推", "due_date": "2026-07-13"})
        with _FakePack() as r:
            r.calendar(lambda s, e: [{"id": "n1", "date": "2026-07-13", "title": "包里要推的", "notify": True},
                                     {"id": "n2", "date": "2026-07-13", "title": "包里不推的"}])

            def boom(s, e):
                raise RuntimeError("x")
            r.calendar(boom)
            self.assertEqual(calhub.dispatch(datetime(2026, 7, 13, 9, 1)), 1)
        self.assertEqual(self.pushed[0][0], "今日日程：包里要推的")

    def test_push_error_does_not_crash_or_repeat(self):
        _wr("2026-07-01", "客户错", "2026-07-14")

        def bad(*a):
            raise RuntimeError("推送服务挂了")
        calhub.PUSH = bad
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 14, 9, 0)), 1)
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 14, 9, 1)), 0)

    def test_concurrent_dispatch_sends_once(self):
        for i in range(5):
            _wr("2026-07-01", "并发%d" % i, "2026-07-15")
        lock = threading.Lock()

        def slow_push(title, body, url, tag):
            time.sleep(0.05)
            with lock:
                self.pushed.append(title)
        calhub.PUSH = slow_push
        counts = []
        ts = [threading.Thread(target=lambda: counts.append(calhub.dispatch(datetime(2026, 7, 15, 9, 0)))) for _ in range(8)]
        [t.start() for t in ts]
        [t.join(20) for t in ts]
        self.assertEqual(sorted(counts), [0] * 7 + [5])
        self.assertEqual(self.pushed, ["今日日程 5 项"])

    def test_corrupt_sent_file_recovers(self):
        _wr("2026-07-01", "客户坏", "2026-07-16")
        os.makedirs(os.path.dirname(calhub._sent_file()), exist_ok=True)
        with open(calhub._sent_file(), "w") as f:
            f.write("{坏")
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 16, 9, 0)), 1)
        self.assertEqual(calhub.dispatch(datetime(2026, 7, 16, 9, 1)), 0)


class CrossCallTest(_Base):
    """插件之间按能力名互相调用（能力注册表，2026-11-28 替换原 ext.call_tool）。"""

    def _log(self):
        path = state_path("data", "plugin_calls.log")
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_call_by_name_disabled_and_audit(self):
        _wr("2026-08-01", "客户互调", "2026-08-02")
        cap = FAKE + ".peek"
        with _FakePack() as r:
            r.capability(cap, lambda a, c: {"ok": True, "who": c.who, "q": a.get("q")}, desc="只读",
                         schema={"q": {"type": "string", "max": 10}})
            r.capability(FAKE + ".put", lambda a, c: {"ok": True}, mode="write", desc="写")
            r.capability(FAKE + ".ext", lambda a, c: {"ok": True}, risk="high", desc="外部")
            r.capability(FAKE + ".loop", lambda a, c: c.call(FAKE + ".loop", {}), desc="自己调自己")
            r.capability(FAKE + ".bad", lambda a, c: 1 / 0, desc="出错")
            code, out = capabilities.call("pack:notes", cap, {"q": "x"})
            self.assertEqual((code, out["who"], out["q"]), (200, "pack:notes", "x"))
            self.assertEqual(capabilities.call("pack:notes", FAKE + ".put")[0], 403)
            self.assertEqual(capabilities.call("pack:notes", FAKE + ".ext")[0], 403)
            self.assertEqual(capabilities.call("pack:notes", FAKE + ".nope")[0], 404)
            self.assertEqual(capabilities.call("pack:notes", FAKE + ".loop")[0], 508)
            self.assertEqual(capabilities.call("pack:notes", FAKE + ".bad")[0], 500)
            code, out = capabilities.call("pack:notes", "calendar.list", {"from": "2026-08-01", "to": "2026-08-31"})
            self.assertEqual(code, 200)
            self.assertEqual([e["title"] for e in out["events"]], ["跟进：客户互调"])
            ext.set_enabled(FAKE, False)
            code, out = capabilities.call("pack:notes", cap)
            self.assertEqual(code, 409)
            self.assertIn("没启用", out["msg"])
        self.assertEqual(capabilities.call("pack:notes", "no_such_plugin.x")[0], 404)
        log = self._log()
        self.assertIn("pack:notes cap %s -> 200" % cap, log)
        self.assertIn("cap %s.put -> 403" % FAKE, log)


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class HubBrowserTest(_Base):
    def _shot(self, w, h, mobile, name):
        today = user_now().date()
        d1 = today.replace(day=3 if today.day != 3 else 4)
        d2 = today.replace(day=18 if today.day != 18 else 19)
        rec = _wr(today.isoformat(), "华东客户 报价跟进", d1.isoformat())
        _wr(today.isoformat(), "宁波项目", d2.isoformat())
        todos.todo_save({"title": "交样品", "due_date": d1.isoformat()})
        countdown_save({"hidden": [], "items": [{"name": "年度展会", "date": d2.isoformat()}]})
        ext.set_enabled("notes", True)
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            try:
                ctx = br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                     device_scale_factor=2 if mobile else 1)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto("http://127.0.0.1:%d/?mode=home&_wb_player_frame=1" % self.server.server_port, wait_until="load")
                cell = 'td.cal-pick[data-d="%d"]' % d1.day
                page.wait_for_selector(cell + " .cal-hub-dots i", timeout=10000)
                self.assertEqual(page.locator('td.cal-pick[data-d="%d"] .cal-hub-dots i' % d2.day).count(), 2)
                self.assertFalse(page.locator("#calHubLegend").is_hidden())
                self.assertIn("工作记录", page.locator("#calHubLegend").inner_text())
                self.assertEqual(page.locator(cell + " .cal-todo-mark").inner_text(), "1")   # 原来的待办徽标还在
                page.locator("#calTable").scroll_into_view_if_needed()
                page.evaluate("() => { document.querySelector('[data-card=calendar]').scrollIntoView({block:'start'}); window.scrollBy(0, -80); }")
                page.screenshot(path="/tmp/cal-hub-%s.png" % name)
                page.locator(cell).click()
                page.wait_for_selector("#calHubList a.cal-hub-item", timeout=10000)
                a = page.locator("#calHubList a.cal-hub-item").first
                self.assertEqual(a.get_attribute("href"), "/?mode=notes&cat=work&id=wr-" + rec["id"])
                self.assertIn("华东客户", a.inner_text())
                page.locator("#calTodoList .cal-todo-title").filter(has_text="交样品").wait_for(timeout=10000)
                self.assertTrue(page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"))
                page.screenshot(path="/tmp/cal-hub-%s-day.png" % name)
                a.click()
                page.wait_for_url("**mode=notes**", timeout=10000)
                self.assertEqual(errors, [])
            finally:
                br.close()
                ext.set_enabled("notes", False)

    def test_desktop(self):
        self._shot(1280, 900, False, "desktop")

    def test_mobile_390(self):
        self._shot(390, 844, True, "mobile")


if __name__ == "__main__":
    unittest.main()
