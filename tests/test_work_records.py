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
from tests import BROWSER_TZ  # 浏览器 = 北京时区的设备（会上报设备时区，2026-12-06）


def app_set(name, value):
    """拆分后同一个名字会被多个 wbcore 模块引用，测试打补丁要每处都换掉（等同拆分前改 app 里的全局变量）。"""
    setattr(app, name, value)
    for mod in app.wbcore.MODULES:
        if hasattr(mod, name):
            setattr(mod, name, value)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class WorkRecordsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-work-records-test-")
        app_set("WORK_RECORDS_FILE", os.path.join(cls.temp.name, "work_records.json"))
        app_set("WORK_RECORDS_LOCK", os.path.join(cls.temp.name, "work_records.lock"))
        app_set("NOTES_FILE", os.path.join(cls.temp.name, "notes.json"))
        app_set("NOTES_LOCK", os.path.join(cls.temp.name, "notes.lock"))
        app.AUTH["is_default"] = False
        cls.token = "work-records-test-session"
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
        cls.temp.cleanup()

    def setUp(self):
        with app._work_records_file_lock(exclusive=True):
            app._work_records_write_unlocked([])
        try:
            os.remove(app.NOTES_FILE)
        except FileNotFoundError:
            pass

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

    def post(self, path, payload, csrf=True):
        return self.request("POST", path, payload, csrf=csrf)

    def query(self, **params):
        path = "/api/work-records?" + urllib.parse.urlencode(params)
        status, _, raw = self.request("GET", path)
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        return json.loads(raw)

    def new_record(self, **overrides):
        data = {
            "work_date": "2026-11-22",
            "customer_project": "客户甲",
            "category": "报价/订单",
            "content": "PA66 报价已发出",
            "result": "客户正在确认",
            "next_step": "周三跟进报价",
            "reminder_date": "2026-11-30",
        }
        data.update(overrides)
        status, _, raw = self.post("/api/work-records/save", data)
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        return json.loads(raw)["record"]

    def test_auth_csrf_and_public_static_resources(self):
        status, _, _ = self.request("GET", "/api/work-records", authenticated=False)
        self.assertEqual(status, 401)
        status, _, _ = self.post("/api/work-records/save", {"content": "unauthorized"}, csrf=False)
        self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/api/work-records/save", {"content": "unauthorized"}, authenticated=False)
        self.assertEqual(status, 401)
        for path, content_type in (
            ("/static/work-records.js?v=20261206wr4", "text/javascript; charset=utf-8"),
            ("/static/work-records.css?v=20261123wr1", "text/css; charset=utf-8"),
        ):
            status, headers, body = self.request("GET", path, authenticated=False)
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-type"], content_type)
            self.assertTrue(body)

    def test_validation_and_bad_filter_ranges(self):
        status, _, _ = self.post("/api/work-records/save", {"work_date": "2026-02-30", "content": "x"})
        self.assertEqual(status, 400)
        status, _, _ = self.post("/api/work-records/save", {"work_date": "2026-11-23", "content": "  "})
        self.assertEqual(status, 400)
        status, _, _ = self.post("/api/work-records/save", {
            "work_date": "2026-11-23", "content": "x", "customer_project": "客" * 121,
        })
        self.assertEqual(status, 400)
        status, _, _ = self.request("GET", "/api/work-records?from=2026-11-24&to=2026-11-23")
        self.assertEqual(status, 400)
        status, _, _ = self.request("GET", "/api/work-records?due=invalid")
        self.assertEqual(status, 400)

    def test_crud_search_and_filters(self):
        first = self.new_record()
        second = self.new_record(
            work_date="2026-11-20", customer_project="客户乙 / 项目乙", category="采购/供应商",
            content="确认样品交期", result="供应商确认周五到货", next_step="通知仓库安排收货",
            reminder_date="2026-11-24",
        )
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(self.query(customer="客户甲")["total"], 1)
        self.assertEqual(self.query(category="采购/供应商")["records"][0]["id"], second["id"])
        date_results = self.query(**{"from": "2026-11-21", "to": "2026-11-23"})
        self.assertEqual(date_results["total"], 1)
        self.assertEqual(date_results["records"][0]["id"], first["id"])
        self.assertEqual(self.query(q="通知仓库")["records"][0]["id"], second["id"])
        self.assertEqual(self.query(q="2026-11-30")["records"][0]["id"], first["id"])

        edited = dict(first)
        edited.update({"work_date": "2026-11-23", "category": "售后服务", "content": "客户确认报价并下单"})
        status, _, raw = self.post("/api/work-records/save", edited)
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        saved = json.loads(raw)["record"]
        self.assertEqual(saved["id"], first["id"])
        self.assertEqual(saved["category"], "售后服务")
        self.assertGreaterEqual(saved["updated_at"], first["updated_at"])

        status, _, raw = self.post("/api/work-records/delete", {"id": second["id"]})
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        status, _, _ = self.post("/api/work-records/delete", {"id": second["id"]})
        self.assertEqual(status, 404)
        self.assertEqual(self.query()["total"], 1)

    def test_reminder_filters_and_concurrent_atomic_writes(self):
        today = datetime.date.fromisoformat(app.user_today())
        overdue = (today - datetime.timedelta(days=1)).isoformat()
        soon = (today + datetime.timedelta(days=3)).isoformat()
        self.new_record(customer_project="逾期项目", reminder_date=overdue)
        self.new_record(customer_project="近期项目", reminder_date=soon)
        self.new_record(customer_project="无提醒", reminder_date="")
        self.assertEqual(self.query(due="overdue")["total"], 1)
        self.assertEqual(self.query(due="soon")["total"], 1)
        self.assertEqual(self.query(due="has")["total"], 2)

        def save_one(i):
            return app.work_records_save({
                "work_date": today.isoformat(), "customer_project": "并发项目 %02d" % i,
                "category": "内部事务", "content": "并发保存 %02d" % i,
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(save_one, range(32)))
        self.assertEqual(len({r["id"] for r in results}), 32)
        self.assertEqual(app.work_records_query({})["total"], 35)
        self.assertEqual(os.stat(app.WORK_RECORDS_FILE).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(app.WORK_RECORDS_LOCK).st_mode & 0o777, 0o600)

    def test_existing_quick_notes_are_unchanged(self):
        old = {"id": 9, "text": "旧随手记", "done": False, "ts": 123}
        app.notes_save([old])
        status, _, raw = self.request("GET", "/api/notes")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["notes"], [old])
        status, _, _ = self.post("/api/notes/add", {"text": "新随手记"})
        self.assertEqual(status, 200)
        status, _, raw = self.request("GET", "/api/notes")
        notes = json.loads(raw)["notes"]
        self.assertEqual(len(notes), 2)
        self.assertIn(old, notes)
        self.assertTrue(os.path.exists(app.WORK_RECORDS_FILE))

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_more_menu_stays_open_inside_player_host(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id=BROWSER_TZ)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            page.goto(self.base + "/", wait_until="domcontentloaded")
            inner = page.frame_locator("#wbPlayerFrame")
            more = inner.locator("#moreTab")
            more.wait_for(state="visible", timeout=10000)
            more.click()
            inner.locator("body.nav-sheet .nav").wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(1200)
            self.assertEqual(inner.locator("body.nav-sheet").count(), 1, "更多菜单不应在点击后立即因导航而收起")
            browser.close()

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_mobile_layout_and_xss_text_rendering(self):
        attack = '<img src=x onerror="window.__record_xss=1">'
        self.new_record(customer_project="安全测试", content=attack)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True, has_touch=True, timezone_id=BROWSER_TZ)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            page.goto(self.base + "/?mode=records&_wb_player_frame=1", wait_until="domcontentloaded")
            page.wait_for_selector(".wr-record", timeout=10000)
            self.assertEqual(page.locator(".wr-record img").count(), 0)
            self.assertEqual(page.evaluate("window.__record_xss || 0"), 0)
            self.assertIn(attack, page.locator(".wr-field p").all_text_contents())
            overflow = page.locator(".wr-page").evaluate("e => e.scrollWidth > e.clientWidth + 1")
            self.assertFalse(overflow, "档案页在 390px 窄屏下不应横向溢出")
            for width in (320, 390):
                page.set_viewport_size({"width": width, "height": 844})
                from_date = page.locator("#wrFrom").bounding_box()
                to_date = page.locator("#wrTo").bounding_box()
                self.assertLessEqual(abs(to_date["y"] - from_date["y"]), 1,
                                     "手机端起止日期应左右并排")
                self.assertGreaterEqual(to_date["x"], from_date["x"] + from_date["width"] - 1,
                                        "手机端起止日期不能相互重叠")
                for selector in ("#wrFrom", "#wrTo"):
                    box = page.locator(selector).bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], width + 1,
                                         "日期控件右侧不能超出手机屏幕")
                    font_size = page.locator(selector).evaluate("e => parseFloat(getComputedStyle(e).fontSize)")
                    self.assertGreaterEqual(font_size, 16, "手机日期输入应避免 iPhone 自动缩放")
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
