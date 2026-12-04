"""黄历给 Agent（2026-12-04）：能力 calendar.almanac，todos.create / todos.update 返回带当天 almanac。
需求：待办和那天的「忌」撞上时 Agent 提醒一句、照样建、不拦截；完全靠 Agent 判断，不做关键词表。
只用标准库，Python 3.9 兼容。

python3 -m unittest -v tests.test_almanac_agent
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
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-almanac-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import calhub, cncal, todo_agent, todos, views_home  # noqa: E402
from wbcore.plugins import capabilities  # noqa: E402

HERE = str(REPO_ROOT)   # 仓库根（测试在 tests/ 下）
DAY = "2026-12-08"   # 固定日期，结果来自仓库根的 lunar_python，和首页日历同一份


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.AUTH["is_default"] = False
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
        self._push = todo_agent._webpush.send
        todo_agent._webpush.send = lambda *a, **k: None

    def tearDown(self):
        todo_agent._webpush.send = self._push

    def req(self, method, path, body=None, bearer=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=15)
        h = {}
        if bearer:
            h["Authorization"] = "Bearer " + bearer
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

    def call(self, capability, params, tok=None):
        return self.req("POST", "/api/agent/plugins/call", {"capability": capability, "params": params},
                        bearer=tok or self.t1)


class AlmanacCapabilityTest(_Base):
    def test_listed_for_agent_as_read(self):
        st, d = self.req("GET", "/api/agent/plugins/tools", bearer=self.t1)
        self.assertEqual(st, 200)
        rows = {(r["plugin"], r["action"]): r for r in d["tools"]}
        row = rows[("calendar", "almanac")]
        self.assertFalse(row["write"])
        self.assertIn("宜", row["desc"])
        self.assertIn("忌", row["desc"])
        # 两个写能力的说明里要求冲突时提醒用户
        self.assertIn("almanac", rows[("todos", "create")]["desc"])
        self.assertIn("提醒用户", rows[("todos", "create")]["desc"])
        self.assertIn("almanac", rows[("todos", "update")]["desc"])

    def test_single_day_shape_matches_home_calendar(self):
        st, d = self.call("calendar.almanac", {"date": DAY})
        self.assertEqual(st, 200, d)
        self.assertTrue(d["ok"])
        self.assertEqual(len(d["days"]), 1)
        day = d["days"][0]
        self.assertEqual(set(day), {"date", "lunar", "yi", "ji"})
        self.assertEqual(day["date"], DAY)
        self.assertIsInstance(day["yi"], list)
        self.assertIsInstance(day["ji"], list)
        self.assertTrue(day["yi"] and day["ji"])
        for x in day["yi"] + day["ji"]:
            self.assertIsInstance(x, str)
        # 和首页日历同一份（同一个取法 cncal.lunar_almanac）
        home = views_home.cal_day_info(date.fromisoformat(DAY))
        self.assertEqual(day["yi"], home["yi"])
        self.assertEqual(day["ji"], home["ji"])
        self.assertEqual(day["lunar"], home["lunar"])

    def test_default_today_and_range(self):
        st, d = self.call("calendar.almanac", {})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["days"][0]["date"], d["today"])
        self.assertEqual(len(d["days"]), 1)
        st, d = self.call("calendar.almanac", {"date": "2026-12-01", "to": "2026-12-31"})
        self.assertEqual(st, 200, d)
        self.assertEqual([x["date"] for x in d["days"]],
                         [(date(2026, 12, 1) + timedelta(days=i)).isoformat() for i in range(31)])

    def test_bad_params(self):
        for p in ({"date": "2026-2-1"}, {"date": "2026-02-30"}, {"date": "明天"},
                  {"date": "2026-12-10", "to": "2026-12-09"}, {"date": "2026-12-01", "to": "2027-01-01"},
                  {"date": "2026-12-01", "to": "x"}, {"date": 20261201}, {"date": "2026-12-01", "nope": 1}):
            st, d = self.call("calendar.almanac", p)
            self.assertEqual(st, 400, (p, d))
            self.assertFalse(d["ok"])

    def test_needs_agent_token(self):
        st, _ = self.req("POST", "/api/agent/plugins/call", {"capability": "calendar.almanac", "params": {}})
        self.assertEqual(st, 401)
        st, _ = self.req("POST", "/api/agent/plugins/call", {"capability": "calendar.almanac", "params": {}}, bearer="bad")
        self.assertEqual(st, 401)

    def test_lunar_failure_is_500_not_crash(self):
        orig = calhub.lunar_almanac

        def boom(d):
            raise RuntimeError("lunar down")
        calhub.lunar_almanac = boom
        try:
            st, d = self.call("calendar.almanac", {"date": DAY})
        finally:
            calhub.lunar_almanac = orig
        self.assertEqual(st, 500)
        self.assertFalse(d["ok"])


class TodoAlmanacTest(_Base):
    def expected(self, day):
        a = cncal.lunar_almanac(date.fromisoformat(day))
        return {"date": day, "yi": a["yi"], "ji": a["ji"]}

    def test_create_with_date_carries_almanac(self):
        st, d = self.call("todos.create", {"title": "去苏州拜访客户", "due_date": DAY, "due_time": "10:00"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["almanac"], self.expected(DAY))
        self.assertEqual(len(todos.todos_load()), 1)
        self.assertNotIn("almanac", todos.todos_load()[0])   # 黄历不进待办数据

    def test_create_without_date_has_no_almanac(self):
        st, d = self.call("todos.create", {"title": "整理报价单"})
        self.assertEqual(st, 200, d)
        self.assertNotIn("almanac", d)
        self.assertEqual(len(todos.todos_load()), 1)

    def test_lunar_failure_still_creates(self):
        orig = calhub.lunar_almanac

        def boom(d):
            raise RuntimeError("lunar down")
        calhub.lunar_almanac = boom
        try:
            st, d = self.call("todos.create", {"title": "签合同", "due_date": DAY})
        finally:
            calhub.lunar_almanac = orig
        self.assertEqual(st, 200, d)
        self.assertTrue(d["ok"])
        self.assertNotIn("almanac", d)
        rows = todos.todos_load()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "签合同")

    def test_update_only_when_date_changes(self):
        st, d = self.call("todos.create", {"title": "搬家", "due_date": DAY})
        self.assertEqual(st, 200, d)
        tid = d["todo"]["id"]
        st, d = self.call("todos.update", {"id": tid, "title": "搬家（新办公室）"})
        self.assertEqual(st, 200, d)
        self.assertNotIn("almanac", d)
        st, d = self.call("todos.update", {"id": tid, "due_date": DAY})   # 日期没变
        self.assertEqual(st, 200, d)
        self.assertNotIn("almanac", d)
        st, d = self.call("todos.update", {"id": tid, "due_date": "2026-12-09"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["almanac"], self.expected("2026-12-09"))
        st, d = self.call("todos.update", {"id": tid, "due_date": ""})   # 取消日期
        self.assertEqual(st, 200, d)
        self.assertNotIn("almanac", d)

    def test_update_lunar_failure_still_updates(self):
        st, d = self.call("todos.create", {"title": "出差", "due_date": DAY})
        tid = d["todo"]["id"]
        orig = calhub.lunar_almanac
        calhub.lunar_almanac = lambda d: {}[0]
        try:
            st, d = self.call("todos.update", {"id": tid, "due_date": "2026-12-10"})
        finally:
            calhub.lunar_almanac = orig
        self.assertEqual(st, 200, d)
        self.assertNotIn("almanac", d)
        self.assertEqual(todos.todos_load()[0]["due_date"], "2026-12-10")

    def test_update_others_still_forbidden(self):
        st, d = self.call("todos.create", {"title": "出差", "due_date": DAY})
        st, d = self.call("todos.update", {"id": d["todo"]["id"], "due_date": "2026-12-10"}, tok=self.t2)
        self.assertEqual(st, 403)
        self.assertNotIn("almanac", d)


class StaticTest(unittest.TestCase):
    def test_skill_rule_present(self):
        with open(os.path.join(HERE, "muse-workbench", "SKILL.md"), encoding="utf-8") as f:
            s = f.read()
        sec = s[s.index("## 待办"):]
        sec = sec[:sec.index("\n## ", 5)]
        self.assertIn("almanac", sec)
        self.assertIn("忌", sec)
        self.assertIn("calendar.almanac", s)

    def test_no_duplicate_lunar_logic(self):
        # 黄历只在 cncal.lunar_almanac 里取一份，views_home / calhub / todo_agent 不再各写一份
        for name in ("wbcore/views_home.py", "wbcore/calhub.py", "wbcore/todo_agent.py"):
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                self.assertNotIn("getDayJi", f.read(), name)

    def test_py39_syntax(self):
        import ast
        for name in ("wbcore/cncal.py", "wbcore/calhub.py", "wbcore/todo_agent.py", "wbcore/views_home.py",
                     "tests/test_almanac_agent.py"):
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                src = f.read()
            ast.parse(src, filename=name, feature_version=(3, 9))
            self.assertIsNone(re.search(r"^\s*match\s+\S.*:\s*$", src, re.M), name)


if __name__ == "__main__":
    unittest.main()
