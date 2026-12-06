"""Agent 建待办（wbcore/todo_agent.py + wbcore/todos.py，2026-11-28）：todos.list/create/update 工具、越权、限额、校验、
未授权、来源标记、旧数据兼容、手机通知、插件互调仍只读、首页「Agent 建」标记（浏览器，截图 /tmp/todo-nav-todo-*.png）。

python3 -m unittest -v tests.test_todo_agent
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
from datetime import datetime
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-todoagent-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import todo_agent, todos  # noqa: E402
from tests import BROWSER_TZ, beijing_local_tz  # noqa: E402
from wbcore.plugins import capabilities, packs as ext, agent_tools as plugintools  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

OLD_ID = "a" * 32


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.AUTH["is_default"] = False
        cls.token = "todoagent-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        toks = app.agent_tokens()
        cls.a1, cls.a2 = "muse", "muse-2"
        cls.t1, cls.t2 = toks[cls.a1], toks[cls.a2]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        with todos._file_lock(exclusive=True):
            todos._write_unlocked([])
        self.pushes = []
        self._orig = todo_agent._webpush.send
        todo_agent._webpush.send = lambda *a, **k: self.pushes.append(a)

    def tearDown(self):
        todo_agent._webpush.send = self._orig

    def req(self, method, path, body=None, bearer=None, cookie=False, xwb=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        h = {}
        if bearer:
            h["Authorization"] = "Bearer " + bearer
        if cookie:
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

    def call(self, action, params, tok=None):
        return self.req("POST", "/api/agent/plugins/call", {"plugin": "todos", "action": action, "params": params},
                        bearer=tok or self.t1)

    def wait_push(self, n=1):
        for _ in range(50):
            if len(self.pushes) >= n:
                return
            time.sleep(0.05)


class TodoAgentToolTest(_Base):
    def test_tools_listed_with_write_flags(self):
        st, d = self.req("GET", "/api/agent/plugins/tools", bearer=self.t1)
        self.assertEqual(st, 200)
        rows = {(r["plugin"], r["action"]): r for r in d["tools"]}
        self.assertFalse(rows[("todos", "list")]["write"])
        self.assertTrue(rows[("todos", "create")]["write"])
        self.assertTrue(rows[("todos", "update")]["write"])
        self.assertTrue(rows[("todos", "create")]["allowed"])
        self.assertFalse(rows[("todos", "create")]["needs_confirm"])
        self.assertEqual(rows[("todos", "create")]["plugin_name"], "日历待办")

    def test_create_marks_source_notifies_and_keeps_reminder(self):
        st, d = self.call("create", {"title": "给张三回电话", "due_date": "2026-12-03", "due_time": "10:00",
                                      "reminder_at": "2026-12-03T09:30", "priority": "high"})
        self.assertEqual(st, 200, d)
        t = d["todo"]
        self.assertEqual(t["created_by"], "agent:muse")
        self.assertTrue(t["mine"])
        rows = todos.todos_load()
        self.assertEqual(rows[0]["created_by"], "agent:muse")
        self.assertEqual(rows[0]["reminder_at"], "2026-12-03T09:30")
        self.assertEqual(rows[0]["priority"], "high")
        self.wait_push()
        self.assertEqual(len(self.pushes), 1)
        self.assertIn("建了待办", self.pushes[0][0])
        self.assertIn("给张三回电话", self.pushes[0][1])
        # 到点提醒沿用原有机制
        sent = []
        todos.dispatch_todo_reminders(lambda text, key: sent.append(text) or True, datetime(2026, 12, 3, 9, 31))
        self.assertEqual(len(sent), 1)
        self.assertIn("给张三回电话", sent[0])
        # 用户界面接口能看到来源
        st, q = self.req("GET", "/api/todos?month=2026-12", cookie=True)
        self.assertEqual(q["todos"][0]["created_by"], "agent:muse")

    def test_create_validation_reuses_todo_rules(self):
        for bad in ({}, {"title": ""}, {"title": "x" * 301}, {"title": "a", "due_date": "2026-13-01"},
                    {"title": "a", "due_time": "10:00"}, {"title": "a", "due_date": "2026-12-01", "due_time": "25:00"},
                    {"title": "a", "reminder_at": "2026-12-01 09:00"}, {"title": "a", "priority": "urgent"},
                    {"title": 5}):
            st, d = self.call("create", bad)
            self.assertEqual(st, 400, (bad, d))
            self.assertFalse(d["ok"])
        self.assertEqual(todos.todos_load(), [])
        self.assertEqual(self.pushes, [])
        st, d = self.call("create", {"title": "未安排日期也行"})
        self.assertEqual(st, 200)
        self.assertEqual(d["todo"]["due_date"], "")
        self.assertEqual(d["todo"]["priority"], "normal")

    def test_daily_limit_per_agent(self):
        for i in range(todos.AGENT_CREATE_PER_DAY):
            todos.todo_agent_create("muse", {"title": "t%d" % i})
        st, d = self.call("create", {"title": "第 31 条"})
        self.assertEqual(st, 429)
        self.assertIn("30", d["msg"])
        st, d = self.call("create", {"title": "别的 Agent 不受影响"}, tok=self.t2)
        self.assertEqual(st, 200)
        # 昨天建的不算今天
        with todos._file_lock(exclusive=True):
            rows = todos._read_unlocked()
            for r in rows:
                if r.get("created_by") == "agent:muse":
                    r["created_at"] -= 2 * 86400
            todos._write_unlocked(rows)
        st, d = self.call("create", {"title": "第二天又能建"})
        self.assertEqual(st, 200)
        st, d = self.call("list", {"mine": True})
        self.assertEqual(d["created_today"], 1)
        self.assertEqual(d["limit_per_day"], 30)

    def test_concurrent_creates_respect_limit(self):
        for i in range(todos.AGENT_CREATE_PER_DAY - 3):
            todos.todo_agent_create("muse", {"title": "t%d" % i})
        res = []
        ths = [threading.Thread(target=lambda: res.append(self.call("create", {"title": "并发"})[0])) for _ in range(8)]
        [t.start() for t in ths]
        [t.join() for t in ths]
        self.assertEqual(sorted(res), [200] * 3 + [429] * 5)
        self.assertEqual(todos.agent_created_today("muse"), 30)
        self.assertEqual(len(todos.todos_load()), 30)

    def test_update_own_only(self):
        st, d = self.call("create", {"title": "原标题", "due_date": "2026-12-05", "reminder_at": "2026-12-05T08:00"})
        rid = d["todo"]["id"]
        with todos._file_lock(exclusive=True):   # 假装提醒已发
            rows = todos._read_unlocked()
            rows[0]["reminder_sent_at"] = 123
            todos._write_unlocked(rows)
        st, d = self.call("update", {"id": rid, "title": "新标题", "reminder_at": "2026-12-05T09:00"})
        self.assertEqual(st, 200, d)
        row = todos.todos_load()[0]
        self.assertEqual((row["title"], row["due_date"], row["reminder_at"], row["reminder_sent_at"]),
                         ("新标题", "2026-12-05", "2026-12-05T09:00", 0))
        self.assertEqual(row["created_by"], "agent:muse")
        st, d = self.call("update", {"id": rid, "done": True})
        self.assertEqual(st, 200)
        self.assertTrue(todos.todos_load()[0]["done"])
        # 另一个 Agent 不能改
        st, d = self.call("update", {"id": rid, "title": "抢"}, tok=self.t2)
        self.assertEqual(st, 403)
        # 用户建的不能改
        user = todos.todo_save({"title": "用户自己的"})
        st, d = self.call("update", {"id": user["id"], "title": "改用户的"})
        self.assertEqual(st, 403)
        self.assertEqual(next(r for r in todos.todos_load() if r["id"] == user["id"])["title"], "用户自己的")
        # 校验
        for bad in ({"id": rid}, {"id": "xyz", "title": "a"}, {"id": rid, "due_date": "2026-02-30"},
                    {"id": rid, "due_date": "", "due_time": "10:00"}, {"id": rid, "done": "yes"}, {"id": rid, "title": ""}):
            st, d = self.call("update", bad)
            self.assertEqual(st, 400, (bad, d))
        st, d = self.call("update", {"id": "b" * 32, "title": "x"})
        self.assertEqual(st, 404)
        self.assertEqual(todos.todos_load()[1]["title"], "新标题")

    def test_user_edit_keeps_source_and_legacy_rows_are_user(self):
        with todos._file_lock(exclusive=True):   # 旧数据：没有 created_by，也没有 priority
            todos._write_unlocked([{"id": OLD_ID, "title": "旧待办", "due_date": "2026-12-01", "due_time": "",
                                    "reminder_at": "", "done": False, "created_at": 1, "updated_at": 1, "reminder_sent_at": 0},
                                   {"id": "c" * 32, "title": "坏来源", "due_date": "", "due_time": "", "reminder_at": "",
                                    "done": False, "created_at": 1, "updated_at": 1, "reminder_sent_at": 0,
                                    "created_by": "root"}])
        rows = todos.todos_load()
        self.assertNotIn("created_by", rows[0])
        self.assertNotIn("created_by", rows[1])     # 形状不对的来源当作用户建的
        st, d = self.call("update", {"id": OLD_ID, "title": "x"})
        self.assertEqual(st, 403)
        st, d = self.call("list", {})
        self.assertEqual({t["created_by"] for t in d["todos"]}, {"user"})
        # 旧接口照旧
        st, q = self.req("POST", "/api/todos/save", {"id": OLD_ID, "title": "旧待办改", "due_date": "2026-12-01"},
                         cookie=True, xwb=True)
        self.assertEqual(st, 200, q)
        self.assertNotIn("created_by", todos.todos_load()[0])
        # 用户在界面改 Agent 建的：来源保留
        st, d = self.call("create", {"title": "Agent 的"})
        rid = d["todo"]["id"]
        st, q = self.req("POST", "/api/todos/save", {"id": rid, "title": "用户改过", "due_date": "2026-12-09"},
                         cookie=True, xwb=True)
        self.assertEqual(st, 200)
        row = next(r for r in todos.todos_load() if r["id"] == rid)
        self.assertEqual((row["title"], row["created_by"]), ("用户改过", "agent:muse"))
        st, d = self.call("update", {"id": rid, "priority": "low"})
        self.assertEqual(st, 200)

    def test_list_filters(self):
        self.call("create", {"title": "我的 A", "due_date": "2026-12-02"})
        self.call("create", {"title": "别人的 B"}, tok=self.t2)
        u = todos.todo_save({"title": "用户 C", "due_date": "2026-11-02"})
        todos.todo_set_done(u["id"], True)
        st, d = self.call("list", {})
        self.assertEqual({t["title"] for t in d["todos"]}, {"我的 A", "别人的 B"})
        st, d = self.call("list", {"include_done": True, "month": "2026-11"})
        self.assertEqual({t["title"] for t in d["todos"]}, {"用户 C", "别人的 B"})   # 月份只筛有日期的，未安排的都给
        st, d = self.call("list", {"mine": True})
        self.assertEqual([t["title"] for t in d["todos"]], ["我的 A"])
        st, d = self.call("list", {"q": "B"})
        self.assertEqual([t["title"] for t in d["todos"]], ["别人的 B"])
        st, d = self.call("list", {"month": "2026-1"})
        self.assertEqual(st, 400)

    def test_unauthorized(self):
        st, _ = self.req("POST", "/api/agent/plugins/call", {"plugin": "todos", "action": "create", "params": {"title": "x"}})
        self.assertEqual(st, 401)
        st, _ = self.req("POST", "/api/agent/plugins/call", {"plugin": "todos", "action": "create", "params": {"title": "x"}},
                         bearer="wrong-token")
        self.assertEqual(st, 401)
        st, _ = self.req("POST", "/api/agent/plugins/call", {"plugin": "todos", "action": "create", "params": {"title": "x"}},
                         cookie=True, xwb=True)   # 用户会话不能冒充 Agent
        self.assertIn(st, (401, 403))
        self.assertEqual(todos.todos_load(), [])
        st, d = self.call("delete", {"id": OLD_ID})
        self.assertEqual(st, 404)

    def test_cross_plugin_write_needs_grant(self):
        """2026-12-02 二期：插件之间不能直接写（原来是没授权 403 not_granted，现在一律 403 cross_write），读照常。"""
        code, out = capabilities.call("pack:notes", "todos.create", {"title": "x"})
        self.assertEqual((code, out["error"]), (403, "cross_write"))
        self.assertEqual(todos.todos_load(), [])
        code, out = capabilities.call("pack:notes", "calendar.list", {})
        self.assertEqual(code, 200)


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class TodoAgentBrowserTest(_Base):
    @beijing_local_tz()
    def test_agent_badge_in_day_popup(self):
        today = todos.user_now().date().isoformat()
        todos.todo_agent_create("muse", {"title": "Agent 帮我记的事", "due_date": today, "due_time": "15:00"})
        todos.todo_save({"title": "我自己记的事", "due_date": today})
        pw = sync_playwright().start()
        br = pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
        try:
            for theme in ("light", "dark"):
                for w, h, m, tag in ((1280, 860, False, "desktop"), (390, 844, True, "mobile")):
                    ctx = br.new_context(viewport={"width": w, "height": h}, is_mobile=m, has_touch=m, device_scale_factor=2 if m else 1,
                                         timezone_id=BROWSER_TZ)
                    ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                    ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s');localStorage.setItem('wb_bg_off','1')}catch(e){}" % theme)
                    page = ctx.new_page()
                    page.goto("http://127.0.0.1:%d/?mode=home&_wb_player_frame=1" % self.server.server_port, wait_until="load")
                    if not page.locator("#calTable").is_visible():
                        page.locator("#moreH").click(timeout=5000)
                    page.locator("#calTable td.cal-pick.today").click()
                    page.locator(".cal-todo-agent").first.wait_for()
                    self.assertEqual(page.locator(".cal-todo-agent").count(), 1)
                    self.assertEqual(page.locator(".cal-todo-item:has(.cal-todo-agent) .cal-todo-title").inner_text().replace("Agent 建", "").strip(),
                                     "Agent 帮我记的事")
                    page.wait_for_timeout(300)
                    page.screenshot(path="/tmp/todo-nav-todo-%s-%s.png" % (tag, theme))
                    ctx.close()
        finally:
            br.close()
            pw.stop()


if __name__ == "__main__":
    unittest.main()
