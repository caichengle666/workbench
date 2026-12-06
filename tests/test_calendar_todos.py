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
import concurrent.futures
import datetime
import http.client
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer

import app
from tests import BROWSER_TZ, beijing_local_tz

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


def app_set(name, value):
    """拆分后的模块由 app 兼容导出；测试数据路径必须同步设到实际所属模块。"""
    setattr(app, name, value)
    for module in app.wbcore.MODULES:
        if hasattr(module, name):
            setattr(module, name, value)


class CalendarTodosTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-calendar-todos-test-")
        cls.saved = {}
        for name in ("TODOS_FILE", "TODOS_LOCK", "CHAT_DIR", "CHAT_HISTORY_DIR", "CHAT_LOCK", "CHAT_SEQ_DIR"):
            cls.saved[name] = getattr(app, name)
        app_set("TODOS_FILE", os.path.join(cls.temp.name, "todos.json"))
        app_set("TODOS_LOCK", os.path.join(cls.temp.name, "todos.lock"))
        chat_dir = os.path.join(cls.temp.name, "chat")
        app_set("CHAT_DIR", chat_dir)
        app_set("CHAT_HISTORY_DIR", os.path.join(chat_dir, "history"))
        app_set("CHAT_LOCK", os.path.join(chat_dir, "history.lock"))
        app_set("CHAT_SEQ_DIR", os.path.join(chat_dir, "seq"))
        app.AUTH["is_default"] = False
        cls.token = "calendar-todos-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        app._SESSIONS.pop(cls.token, None)
        for name, value in cls.saved.items():
            app_set(name, value)
        cls.temp.cleanup()

    def setUp(self):
        with app.wbcore.todos._file_lock(exclusive=True):
            app.wbcore.todos._write_unlocked([])
        for aid in ("muse", "muse-2"):
            path = app.chat_history_path(aid)
            if os.path.exists(path):
                os.remove(path)

    def request(self, method, path, payload=None, authenticated=True, csrf=True):
        headers = {"Connection": "close"}
        if authenticated:
            headers["Cookie"] = "wb_sess=" + self.token
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if csrf:
                headers["X-WB"] = "1"
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        result = (response.status, {k.lower(): v for k, v in response.getheaders()}, raw)
        conn.close()
        return result

    def post(self, path, payload, csrf=True, authenticated=True):
        return self.request("POST", path, payload, csrf=csrf, authenticated=authenticated)

    def new_todo(self, **overrides):
        payload = {"title": "跟进报价", "due_date": "2026-11-25", "due_time": "15:30", "reminder_at": ""}
        payload.update(overrides)
        status, _, raw = self.post("/api/todos/save", payload)
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        return json.loads(raw)["todo"]

    def test_auth_csrf_and_legacy_calendar_contract(self):
        status, _, _ = self.request("GET", "/api/todos", authenticated=False)
        self.assertEqual(status, 401)
        status, _, _ = self.post("/api/todos/save", {"title": "不应保存"}, csrf=False)
        self.assertEqual(status, 403)
        status, _, _ = self.post("/api/todos/save", {"title": "不应保存"}, authenticated=False)
        self.assertEqual(status, 401)
        status, _, raw = self.request("GET", "/api/calendar?y=2026&m=11")
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        calendar = json.loads(raw)
        self.assertEqual(set(calendar), {"ok", "month"})
        self.assertEqual((calendar["month"]["y"], calendar["month"]["m"]), (2026, 11))

    def test_analysis_requires_auth_csrf_and_only_runs_on_explicit_action(self):
        calls = []
        original = app.chat_append
        def capture(agent, sender, text, *args, **kwargs):
            calls.append((agent, sender, text))
            return original(agent, sender, text, *args, **kwargs)
        app_set("chat_append", capture)
        try:
            status, _, _ = self.request("GET", "/api/todos/analyze?id=" + "a" * 32 + "&agent=muse", authenticated=False)
            self.assertEqual(status, 401)
            status, _, _ = self.post("/api/todos/analyze", {"title": "未授权分析"}, authenticated=False)
            self.assertEqual(status, 401)
            status, _, _ = self.post("/api/todos/analyze", {"title": "缺 CSRF"}, csrf=False)
            self.assertEqual(status, 403)
            status, _, _ = self.post("/api/todos/confirm-analysis", {"items": [{"title": "缺 CSRF"}]}, csrf=False)
            self.assertEqual(status, 403)
            status, _, _ = self.request("GET", "/api/todos/analyze?id=" + "b" * 32 + "&agent=muse")
            self.assertEqual(status, 404)
            status, _, raw = self.post("/api/todos/save", {"title": "普通手动待办"})
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            self.assertEqual(calls, [], "读取和普通保存都不能触发 Agent 分析")
            status, _, raw = self.post("/api/todos/analyze", {"title": "整理客户报价", "due_date": "2026-11-25"})
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            result = json.loads(raw)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0:2], ("muse", "user"))
            self.assertIn("[TODO_ANALYSIS:%s]" % result["analysis_id"], calls[0][2])
            self.assertEqual(len(app.todos_load()), 1, "分析请求不能自动创建待办")
        finally:
            app_set("chat_append", original)

    def test_analysis_rejects_duplicate_until_matching_agent_reply_arrives(self):
        original = app.chat_append
        calls = []
        def capture(agent, sender, text, *args, **kwargs):
            calls.append((agent, sender, text))
            return original(agent, sender, text, *args, **kwargs)
        app_set("chat_append", capture)
        try:
            status, _, raw = self.post("/api/todos/analyze", {"title": "准备客户报价"})
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            analysis_id = json.loads(raw)["analysis_id"]
            status, _, raw = self.post("/api/todos/analyze", {"title": "不应重复入队"})
            self.assertEqual(status, 409)
            self.assertEqual(len(calls), 1)
            original("muse", "muse", json.dumps({"analysis_id": analysis_id}))
            status, _, raw = self.post("/api/todos/analyze", {"title": "回复后可继续分析"})
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(app.todos_load()), 0)
        finally:
            app_set("chat_append", original)

    def test_analysis_result_is_validated_and_saved_only_after_confirmation(self):
        existing = self.new_todo(title="现有报价会议", due_date="2026-11-25", due_time="15:30")
        before = len(app.todos_load())
        original = app.chat_append
        def respond(agent, sender, text, *args, **kwargs):
            message_id = original(agent, sender, text, *args, **kwargs)
            if sender == "user" and "[TODO_ANALYSIS:" in text:
                analysis_id = text.split("[TODO_ANALYSIS:", 1)[1].split("]", 1)[0]
                reply = {
                    "analysis_id": analysis_id,
                    "summary": "<script>只作为文本展示</script>",
                    "suggestions": [{
                        "title": '<img src=x onerror="window.__todo_xss=1">',
                        "priority": "high", "due_date": "2026-11-25", "due_time": "15:30",
                        "reminder_at": "2026-11-25T14:30", "reason": "优先完成报价核对",
                        "calendar_conflicts": [{"todo_id": "f" * 32, "reason": "伪造引用应忽略"}],
                    }],
                }
                original(agent, agent, json.dumps(reply, ensure_ascii=False))
            return message_id
        app_set("chat_append", respond)
        try:
            status, _, raw = self.post("/api/todos/analyze", {"title": "跟进客户报价", "due_date": "2026-11-25"})
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            start = json.loads(raw)
            self.assertEqual(len(app.todos_load()), before)
            status, _, raw = self.request("GET", "/api/todos/analyze?id=%s&agent=%s" %
                                          (start["analysis_id"], urllib.parse.quote(start["agent"])))
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            result = json.loads(raw)
            self.assertEqual(result["status"], "ready")
            suggestion = result["analysis"]["suggestions"][0]
            self.assertEqual(suggestion["title"], '<img src=x onerror="window.__todo_xss=1">')
            self.assertEqual(suggestion["priority"], "high")
            self.assertEqual([item["id"] for item in suggestion["conflicts"]], [existing["id"]])
            self.assertEqual(suggestion["same_day"][0]["id"], existing["id"])
            self.assertEqual(len(app.todos_load()), before, "结果展示阶段不能自动写入待办")
            status, _, raw = self.post("/api/todos/confirm-analysis", {"items": [{
                "title": suggestion["title"], "priority": suggestion["priority"],
                "due_date": suggestion["due_date"], "due_time": suggestion["due_time"],
                "reminder_at": suggestion["reminder_at"],
            }]})
            self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
            saved = json.loads(raw)["todos"]
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["priority"], "high")
            self.assertEqual(len(app.todos_load()), before + 1)
        finally:
            app_set("chat_append", original)

    def test_analysis_parser_rejects_invalid_agent_fields_and_confirmation_is_atomic(self):
        analysis_id = "c" * 32
        context = [{"id": "d" * 32, "title": "存在事项", "due_date": "2026-11-25", "due_time": "10:00"}]
        base = {"analysis_id": analysis_id, "suggestions": [{"title": "合法建议", "due_date": "2026-11-25",
                "due_time": "10:00", "priority": "normal"}]}
        accepted = app.wbcore.todos.todo_analysis_parse(json.dumps(base), analysis_id, context)
        self.assertEqual(accepted["suggestions"][0]["conflicts"][0]["id"], context[0]["id"])
        for bad in (
            {**base, "analysis_id": "e" * 32},
            {**base, "suggestions": [{"title": "坏日期", "due_date": "2026-02-30"}]},
            {**base, "suggestions": [{"title": "坏优先级", "priority": "critical"}]},
            {**base, "suggestions": [{"title": "无日期时不能有时间", "due_time": "10:00"}]},
        ):
            with self.assertRaises(ValueError):
                app.wbcore.todos.todo_analysis_parse(json.dumps(bad), analysis_id, context)
        before = len(app.todos_load())
        status, _, raw = self.post("/api/todos/confirm-analysis", {"items": [
            {"title": "本不应写入", "priority": "high"}, {"title": "无效", "due_time": "10:00"},
        ]})
        self.assertEqual(status, 400, raw.decode("utf-8", "replace"))
        self.assertEqual(len(app.todos_load()), before, "批量确认校验失败时不得留下部分写入")

    def test_api_validation_month_filter_unplanned_and_crud(self):
        a = self.new_todo(title="本月事项")
        b = self.new_todo(title="下月事项", due_date="2026-12-01", due_time="")
        c = self.new_todo(title="未安排事项", due_date="", due_time="", reminder_at="2026-11-24T19:00")
        status, _, raw = self.request("GET", "/api/todos?month=2026-11")
        self.assertEqual(status, 200)
        result = json.loads(raw)
        self.assertEqual([x["id"] for x in result["todos"]], [a["id"]])
        self.assertEqual([x["id"] for x in result["unplanned"]], [c["id"]])
        status, _, _ = self.request("GET", "/api/todos?month=2026-13")
        self.assertEqual(status, 400)
        for invalid in (
            {"title": "坏日期", "due_date": "2026-02-30"},
            {"title": "没日期却有到期时间", "due_time": "09:30"},
            {"title": "坏提醒时间", "reminder_at": "2026-11-24 09:30"},
            {"title": "越界时间", "due_date": "2026-11-24", "due_time": "24:00"},
            {"title": ""},
            {"title": "超长" * 151},
        ):
            status, _, _ = self.post("/api/todos/save", invalid)
            self.assertEqual(status, 400, invalid)
        status, _, raw = self.post("/api/todos/toggle", {"id": a["id"], "done": True})
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        self.assertTrue(json.loads(raw)["todo"]["done"])
        status, _, raw = self.post("/api/todos/save", {"id": a["id"], "title": "修改标题", "due_date": "2026-11-25"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["todo"]["done"], "编辑字段不能意外把已完成事项重置")
        status, _, raw = self.post("/api/todos/delete", {"id": b["id"]})
        self.assertEqual(status, 200)
        status, _, _ = self.post("/api/todos/delete", {"id": b["id"]})
        self.assertEqual(status, 404)

    def test_concurrent_atomic_storage_and_permissions(self):
        def save_one(i):
            return app.todo_save({"title": "并发 %02d" % i, "due_date": "2026-11-25"})
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            rows = list(pool.map(save_one, range(36)))
        self.assertEqual(len({row["id"] for row in rows}), 36)
        self.assertEqual(len(app.todos_load()), 36)
        self.assertEqual(os.stat(app.TODOS_FILE).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(app.TODOS_LOCK).st_mode & 0o777, 0o600)

    def test_priority_is_backward_compatible_with_old_rows_and_edits(self):
        high = app.todo_save({"title": "高优先级", "priority": "high"})
        edited = app.todo_save({"id": high["id"], "title": "修改标题"})
        self.assertEqual(edited["priority"], "high", "旧客户端省略字段时不能重置优先级")
        legacy = dict(edited)
        legacy.pop("priority")
        with app.wbcore.todos._file_lock(exclusive=True):
            app.wbcore.todos._write_unlocked([legacy])
        self.assertEqual(app.todos_load()[0]["priority"], "normal")

    def test_corrupt_store_is_preserved_for_recovery(self):
        original = b'{"partial":'
        with open(app.TODOS_FILE, "wb") as f:
            f.write(original)
        with self.assertRaises(ValueError):
            app.todos_load()
        with open(app.TODOS_FILE, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_changing_reminder_schedule_allows_new_delivery(self):
        item = self.new_todo(title="改期提醒", due_date="2026-11-24", due_time="", reminder_at="2026-11-24T10:00")
        now = datetime.datetime(2026, 11, 24, 10, 2, tzinfo=datetime.timezone.utc)
        first = []
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: first.append(key) or True, now), 1)
        edited = app.todo_save({"id": item["id"], "title": item["title"], "due_date": item["due_date"],
                                "due_time": "", "reminder_at": "2026-11-24T10:01"})
        self.assertEqual(edited["reminder_sent_at"], 0)
        second = []
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: second.append(key) or True, now), 1)
        self.assertNotEqual(first[0], second[0])

    def test_reminders_fire_once_retry_after_failure_and_skip_completed(self):
        active = self.new_todo(title="准时跟进", due_date="2026-11-24", due_time="10:00",
                               reminder_at="2026-11-24T10:00")
        completed = self.new_todo(title="已完成事项", due_date="2026-11-24", reminder_at="2026-11-24T10:00")
        app.todo_set_done(completed["id"], True)
        now = datetime.datetime(2026, 11, 24, 10, 2)
        calls = []
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: calls.append((text, key)) or True,
                                                     datetime.datetime(2026, 11, 24, 9, 59)), 0)
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: calls.append((text, key)) or True, now), 1)
        self.assertEqual(len(calls), 1)
        self.assertIn("准时跟进", calls[0][0])
        self.assertIn("提醒时间：2026-11-24 10:00（北京时间）", calls[0][0])
        self.assertIn("到期：2026-11-24 10:00", calls[0][0])
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: calls.append((text, key)) or True, now), 0)
        self.assertEqual(len(calls), 1)
        pending = self.new_todo(title="发送失败后重试", due_date="", due_time="", reminder_at="2026-11-24T10:00")
        attempts = []
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: attempts.append((text, key)) or False, now), 0)
        self.assertEqual(len(attempts), 1)
        stored = next(row for row in app.todos_load() if row["id"] == pending["id"])
        self.assertEqual(stored["reminder_sent_at"], 0)
        retried = []
        self.assertEqual(app.dispatch_todo_reminders(lambda text, key: retried.append((text, key)) or True, now), 1)
        self.assertEqual(len(retried), 1)
        self.assertEqual(app.dispatch_todo_reminders(lambda _text, _key: True, now), 0)

    def test_chat_notification_idempotency_key(self):
        key = "todo-reminder:" + "a" * 32 + ":2026-11-24T10:00"
        first = app.chat_append("muse", "工作台", "提醒内容", meta={"idempotency_key": key})
        second = app.chat_append("muse", "工作台", "重复投递", meta={"idempotency_key": key})
        self.assertEqual(first, second)
        messages = app.chat_load("muse")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["text"], "提醒内容")
        self.assertEqual(messages[0]["idempotency_key"], key)

    def test_rendered_home_has_calendar_todo_ui_and_public_assets(self):
        status, _, raw = self.request("GET", "/?mode=home&_wb_player_frame=1")
        self.assertEqual(status, 200)
        page = raw.decode("utf-8", "replace")
        for marker in ("calTodoList", "calDayTodoFeedback", "calTodoReminder", "calTodoAnalyze", "calTodoAnalysis",
                       "calDayTodoDialog", "calDayTodoAdd", "aria-labelledby=\"calTodoHeading\"",
                       "calTodoDialog", "aria-labelledby=\"calTodoDialogTitle\"",
                       "/static/calendar-todos.js?v=20261206ct14", "/static/calendar-todos.css?v=20261203tc1", "按本机（这台手机 / 电脑）的时区解释"):
            self.assertIn(marker, page)
        for removed_marker in ("calUnplannedList", "calUnplanned", "calTodoFeedback", "calTodoAdd", "<h3>日历待办</h3>", "未安排"):
            self.assertNotIn(removed_marker, page)
        for path, content_type in (("/static/calendar-todos.js?v=20261206ct14", "text/javascript; charset=utf-8"),
                                   ("/static/calendar-todos.css?v=20261203tc1", "text/css; charset=utf-8")):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-type"], content_type)
            self.assertTrue(body)

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    @beijing_local_tz()
    def test_browser_analysis_is_explicit_safe_and_requires_confirmation(self):
        calls = {"analyze": 0, "confirm": 0}
        analysis_id = "e" * 32
        def analysis_route(route):
            request = route.request
            if request.method == "POST":
                calls["analyze"] += 1
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "analysis_id": analysis_id, "agent": "muse", "message_id": 8,
                }))
            else:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "ok": True, "status": "ready", "analysis": {
                        "analysis_id": analysis_id, "summary": "<img src=x onerror=window.__todo_xss=1>",
                        "suggestions": [{"title": "<img src=x onerror=window.__todo_xss=1>",
                            "priority": "high", "due_date": "2026-11-25", "due_time": "10:00",
                            "reminder_at": "", "reason": "<svg onload=window.__todo_xss=1>",
                            "conflicts": [], "same_day": []}],
                    },
                }, ensure_ascii=False))
        def confirm_route(route):
            calls["confirm"] += 1
            body = route.request.post_data_json
            self.assertEqual(len(body["items"]), 1)
            route.fulfill(status=200, content_type="application/json", body=json.dumps({
                "ok": True, "todos": [{"id": "f" * 32}],
            }))
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id=BROWSER_TZ)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            page.route("**/api/todos/analyze**", analysis_route)
            page.route("**/api/todos/confirm-analysis", confirm_route)
            page.goto(self.base + "/?mode=home&_wb_player_frame=1", wait_until="domcontentloaded")
            if not page.locator("#calTable").is_visible():
                page.locator("#moreH").click(timeout=5000)
            page.locator("#calTable td.cal-pick.today").click()
            page.locator("#calDayTodoAdd").click()
            page.locator("#calTodoTitle").fill("安排一次客户回访")
            self.assertEqual(calls["analyze"], 0, "表单读取或输入不能自动触发 Agent")
            page.locator("#calTodoAnalyze").click()
            page.locator("#calTodoAnalysis .cal-analysis-card").wait_for(state="visible", timeout=10000)
            self.assertEqual(calls["analyze"], 1)
            self.assertEqual(calls["confirm"], 0, "分析结果展示前后都不应自动写入")
            panel = page.locator("#calTodoAnalysis")
            self.assertEqual(panel.locator("img,svg,script").count(), 0)
            self.assertEqual(page.evaluate("window.__todo_xss || 0"), 0)
            self.assertIn("<img src=x", panel.inner_text())
            page.get_by_role("button", name="确认添加选中建议").click()
            page.get_by_text("已确认并添加 1 条待办。", exact=True).wait_for(timeout=10000)
            self.assertEqual(calls["confirm"], 1)
            browser.close()

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    @beijing_local_tz()
    def test_browser_todo_badges_count_only_unfinished_and_update_on_completion(self):
        today = datetime.date.fromisoformat(app.user_today())
        due_date = today.isoformat()
        completed = self.new_todo(title="预先已完成事项", due_date=due_date, due_time="")
        self.new_todo(title="待完成事项 A", due_date=due_date, due_time="")
        self.new_todo(title="待完成事项 B", due_date=due_date, due_time="")
        app.todo_set_done(completed["id"], True)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id=BROWSER_TZ)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            page.goto(self.base + "/?mode=home&_wb_player_frame=1", wait_until="domcontentloaded")
            if not page.locator("#calTable").is_visible():
                page.locator("#moreH").click(timeout=5000)
            page.wait_for_function("document.getElementById('calTodoDate').textContent.trim() === %r" % due_date, timeout=10000)
            self.assertFalse(page.locator("#calDayTodoDialog").evaluate("el => el.open"), "初次加载不应自动打开日期待办弹窗")
            self.assertFalse(page.locator("#calTodoList").is_visible(), "当天清单不应常驻在日历卡片下方")
            card_height = page.locator('[data-card="calendar"]').evaluate("el => el.getBoundingClientRect().height")
            day_cell = page.locator('#calTable td.cal-pick[data-d="%d"]' % today.day)
            day_cell.click()
            self.assertTrue(page.locator("#calDayTodoDialog").evaluate("el => el.open && el.matches(':modal')"))
            self.assertEqual(page.locator('[data-card="calendar"]').evaluate("el => el.getBoundingClientRect().height"), card_height)
            self.assertTrue(page.locator("#calTodoList .cal-todo-item.done").filter(has_text="预先已完成事项").is_visible())
            day_selector = '#calTable td.cal-pick[data-d="%d"] .cal-todo-mark' % today.day
            page.wait_for_function("document.querySelector(%r)?.textContent === '2'" % day_selector, timeout=10000)
            mark = page.locator(day_selector)
            self.assertEqual(mark.evaluate("el => getComputedStyle(el).position"), "absolute")
            self.assertEqual(mark.evaluate("el => getComputedStyle(el).top"), "1px")
            self.assertEqual(mark.evaluate("el => getComputedStyle(el).right"), "1px")
            self.assertEqual(mark.evaluate("el => getComputedStyle(el).backgroundColor"), "rgb(250, 81, 81)")
            self.assertEqual(mark.inner_text(), "2", "已完成事项不应计入日期角标")
            row_a = page.locator("#calTodoList .cal-todo-item").filter(has_text="待完成事项 A")
            row_a.locator(".cal-todo-check").check()
            page.wait_for_function("document.querySelector(%r)?.textContent === '1'" % day_selector, timeout=10000)
            self.assertTrue(page.locator("#calTodoList .cal-todo-item.done").filter(has_text="待完成事项 A").is_visible())
            row_b = page.locator("#calTodoList .cal-todo-item").filter(has_text="待完成事项 B")
            row_b.locator(".cal-todo-check").check()
            page.wait_for_function("!document.querySelector(%r)" % day_selector, timeout=10000)
            self.assertEqual(page.locator("#calTodoList .cal-todo-item").count(), 3, "完成后的事项仍应保留在当天列表")
            self.assertEqual(page.locator("#calTodoList .cal-todo-item.done").count(), 3)
            page.keyboard.press("Escape")
            self.assertFalse(page.locator("#calDayTodoDialog").evaluate("el => el.open"))
            day_cell.click()
            self.assertTrue(page.locator("#calDayTodoDialog").evaluate("el => el.open"))
            page.locator("#calDayTodoClose").click()
            self.assertFalse(page.locator("#calDayTodoDialog").evaluate("el => el.open"))
            browser.close()

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    @beijing_local_tz()
    def test_browser_create_safe_render_and_complete(self):
        today = datetime.date.fromisoformat(app.user_today())
        next_year, next_month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        next_month_date = "%04d-%02d-01" % (next_year, next_month)
        self.new_todo(title="下月日历事项", due_date=next_month_date, due_time="")
        unplanned = self.new_todo(title="没有日期的事项", due_date="", due_time="")
        self.new_todo(title="当天删除失败事项", due_date=today.isoformat(), due_time="")
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id=BROWSER_TZ)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            page.goto(self.base + "/?mode=home&_wb_player_frame=1", wait_until="domcontentloaded")
            if not page.locator("#calTable").is_visible():
                page.locator("#moreH").click(timeout=5000)
            self.assertEqual(page.locator("#calTodos, #calTodoAdd, #calUnplanned, #calUnplannedList").count(), 0)
            self.assertTrue(any(item["id"] == unplanned["id"] for item in app.todos_load()), "移除列表不应删除无日期事项")
            day_cell = page.locator('#calTable td.cal-pick[data-d="%d"]' % today.day)
            day_cell.click()
            self.assertTrue(page.locator("#calDayTodoDialog").evaluate("el => el.open"))
            self.assertTrue(page.locator("#calDayTodoAdd").is_visible(), "点日期后应能直接新增待办")
            page.route("**/api/todos/delete", lambda route: route.fulfill(
                status=503, content_type="application/json", body='{"ok":false,"msg":"临时删除失败"}'))
            page.on("dialog", lambda dialog: dialog.accept())
            page.locator("#calTodoList .cal-todo-item").filter(has_text="当天删除失败事项").locator(
                "button[data-act='delete']").click()
            page.locator("#calDayTodoFeedback").wait_for(state="visible", timeout=5000)
            self.assertEqual(page.locator("#calDayTodoFeedback").inner_text(), "临时删除失败")
            page.unroute("**/api/todos/delete")
            card_height = page.locator('[data-card="calendar"]').evaluate("el => el.getBoundingClientRect().height")
            page.locator("#calDayTodoAdd").click()
            self.assertTrue(page.locator("#calTodoDialog").evaluate("el => el.open && el.matches(':modal')"))
            self.assertEqual(page.locator('[data-card="calendar"]').evaluate("el => el.getBoundingClientRect().height"), card_height)
            page.keyboard.press("Escape")
            self.assertFalse(page.locator("#calTodoDialog").evaluate("el => el.open"))
            self.assertEqual(page.evaluate("document.activeElement.id"), "calDayTodoAdd")
            page.locator("#calDayTodoAdd").click()
            self.assertTrue(page.locator("#calTodoDialog").evaluate("el => el.open && el.matches(':modal')"))
            self.assertEqual(page.locator('[data-card="calendar"]').evaluate("el => el.getBoundingClientRect().height"), card_height)
            page.keyboard.press("Escape")
            self.assertFalse(page.locator("#calTodoDialog").evaluate("el => el.open"))
            self.assertEqual(page.evaluate("document.activeElement.id"), "calDayTodoAdd")
            selected = page.locator("#calTodoDate").inner_text().strip() or "2026-11-24"
            page.locator("#calDayTodoAdd").click()
            page.locator("#calTodoTitle").fill('<img src=x onerror="window.__todo_xss=1">')
            page.locator("#calTodoDueDate").fill(selected)
            page.locator("#calTodoDueTime").fill("18:30")
            page.locator("#calTodoSave").click()
            row = page.locator("#calTodoList .cal-todo-item").filter(has_text="<img src=x")
            row.wait_for(state="visible", timeout=10000)
            self.assertEqual(row.locator("img").count(), 0)
            self.assertEqual(page.evaluate("window.__todo_xss || 0"), 0)
            edit_button = row.locator("button[data-act='edit']")
            edit_button.click()
            self.assertTrue(page.locator("#calTodoDialog").evaluate("el => el.open && el.matches(':modal')"))
            self.assertEqual(page.locator("#calTodoDialogTitle").inner_text(), "编辑日历待办")
            self.assertEqual(page.locator("#calTodoTitle").input_value(), '<img src=x onerror="window.__todo_xss=1">')
            page.locator("#calTodoCancel").click()
            self.assertFalse(page.locator("#calTodoDialog").evaluate("el => el.open"))
            self.assertEqual(page.evaluate("document.activeElement.textContent.trim()"), "编辑")
            row.locator(".cal-todo-check").check()
            page.wait_for_function("document.querySelector('#calTodoList .cal-todo-item.done') !== null", timeout=10000)
            self.assertTrue(page.locator("#calTodoList .cal-todo-item.done .cal-todo-title").inner_text().startswith("<img"))
            page.locator("#calDayTodoClose").click()
            page.locator('.cal-nav button[data-cal="1"]').click()
            page.wait_for_function("document.getElementById('calTodoDate').textContent === %r" % next_month_date, timeout=10000)
            page.locator('#calTable td.cal-pick[data-d="1"]').click()
            page.locator("#calTodoList .cal-todo-title").filter(has_text="下月日历事项").wait_for(state="visible", timeout=10000)
            browser.close()


if __name__ == "__main__":
    unittest.main()
