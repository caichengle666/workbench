"""示例插件 docs/examples/visit_log 端到端：ZIP 上传 → 试跑 → ready → 启用 → 调用 → emit 触发联动建待办 → 日程进日历 →
首页卡片 → 页面令牌调用 → Agent 授权 → 预览只许 read → 停用后规则失效。

用法：python3 -m unittest -v tests.test_plugin_example（只用标准库；运行数据在临时目录）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import io
import json
import os
import re
import time
import unittest
import zipfile

import tests.test_plugin_v2 as v2   # 先导入：它在 import app 之前把 WB_STATE_DIR 设成临时目录
from wbcore import todos
from wbcore.plugins import host as ph
from wbcore.plugins import capabilities as caps
from wbcore.plugins import events, rules

HERE = str(REPO_ROOT)
EXAMPLE = os.path.join(HERE, "docs", "examples", "visit_log")


def example_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for root, _dirs, files in os.walk(EXAMPLE):
            for fn in files:
                if fn.endswith(".pyc"):
                    continue
                full = os.path.join(root, fn)
                z.write(full, os.path.relpath(full, EXAMPLE))
    return buf.getvalue()


class VisitLogExampleTest(v2.Base, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.boot([])
        events.start()

    @classmethod
    def tearDownClass(cls):
        events.stop()
        cls.shutdown()

    def test_end_to_end(self):
        # 安装：上传 ZIP → 草稿；预览只许 read；试跑 → ready → 启用
        st, d = self.req("POST", "/api/plugin-admin/upload", raw=example_zip(), headers={"Content-Type": "application/zip"})
        self.assertEqual(st, 200, d)
        task = d["task"]
        self.assertTrue(task["page"])
        self.assertEqual({c["name"] for c in task["capabilities"]}, {"visit_log.list", "visit_log.add"})
        self.assertEqual([e["name"] for e in task["events"]], ["visit_log.added"])
        self.assertTrue(task["calendar"])
        self.assertTrue(task["test_required"])
        st, d = self.req("POST", "/api/plugin-admin/draft-exec", {"task": task["id"], "capability": "add",
                                                                  "args": {"customer": "预览"}, "preview": True})
        self.assertEqual(st, 403, d)
        st, d = self.req("POST", "/api/plugin-admin/draft-exec", {"task": task["id"], "capability": "add",
                                                                  "args": {"customer": "试跑客户", "next_date": "2026-12-05"}})
        self.assertTrue(d.get("ok"), d)
        self.assertEqual(d["emitted"][0]["name"], "visit_log.added")     # 试跑时事件只收集
        st, d = self.req("POST", "/api/plugin-admin/draft-exec", {"task": task["id"], "capability": "add",
                                                                  "args": {"customer": "x", "next_date": "12/05"}})
        self.assertFalse(d["result"]["ok"], d)
        st, d = self.req("POST", "/api/plugin-admin/draft", {"op": "ready", "task": task["id"]})
        self.assertTrue(d.get("ok"), d)
        st, d = self.req("POST", "/api/plugin-admin/draft", {"op": "enable", "task": task["id"]})
        self.assertTrue(d.get("ok"), d)
        self.assertEqual(ph.plugin_status("visit_log"), "on")
        # 试跑的数据不进正式数据
        st, d = self.ucall("visit_log", "list")
        self.assertEqual((st, d["items"]), (200, []), d)

        # 联动：visit_log.added 且 customer 包含「华东」 → 建待办
        r = rules.create({"name": "拜访→待办", "event": "visit_log.added",
                          "conditions": [{"field": "customer", "op": "contains", "value": "华东"}],
                          "actions": [{"capability": "todos.create", "args": {"title": "跟进 {{payload.customer}}"}}],
                          "cooldown": 0})
        today = time.strftime("%Y-%m-%d")
        st, d = self.ucall("visit_log", "add", {"customer": "华东客户", "note": "谈了报价", "next_date": today})
        self.assertEqual(st, 200, d)
        self.assertTrue(d["item"]["id"].startswith("v-"))
        st, d = self.ucall("visit_log", "add", {"customer": "华南客户"})
        self.assertTrue(events.drain(15))
        with open(todos.TODOS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        titles = [t.get("title") for t in (raw if isinstance(raw, list) else raw.get("items", []))]
        self.assertIn("跟进 华东客户", titles)
        self.assertNotIn("跟进 华南客户", titles)

        st, d = self.ucall("visit_log", "list", {"customer": "华东"})
        self.assertEqual([x["customer"] for x in d["items"]], ["华东客户"])

        # 日程：跟进日期上首页日历
        st, d = self.req("GET", "/api/calendar/events?from=%s&to=%s" % (today, today))
        self.assertEqual(st, 200, d)
        self.assertTrue(any(e["source"] == "visit_log" and e["title"] == "跟进 华东客户" and e["notify"] for e in d["events"]), d)
        src = next(s for s in d["sources"] if s["id"] == "visit_log")
        self.assertEqual((src["name"], src["color"]), ("客户跟进", "#2563eb"))

        # 卡片：首页卡片调 list（params limit 8）
        card = next(c for c in ph.home_cards() if c["plugin"] == "visit_log")
        self.assertEqual((card["action"], card["params"], card["type"]), ("list", {"limit": 8}, "table"))
        st, d = self.ucall("visit_log", card["action"], card["params"])
        self.assertEqual(st, 200, d)

        # 页面：服务端注入令牌，WB.call 按令牌认身份
        st, html = self.req("GET", "/plugin-ui/visit_log/index.html")
        self.assertEqual(st, 200)
        tok = re.search(r'name="wb-plugin-token" content="([^"]+)"', html).group(1)
        st, d = self.req("POST", "/api/plugin-page/call", {"capability": "list", "args": {"limit": 5}},
                         headers={"X-WB-Plugin": tok})
        self.assertEqual(st, 200, d)
        self.assertEqual(len(d["items"]), 2)

        # Agent：add 撤销不了（用户插件没有撤销钩子），2026-12-02 二期起不用授权、每次弹窗问，用户「允许这一次」才执行
        st, d = self.req("POST", "/api/agent/plugins/call", {"capability": "visit_log.add", "params": {"customer": "A"}}, agent=True)
        self.assertEqual(st, 202, d)
        self.assertIn(d["confirm_id"], [x["id"] for x in self.req("GET", "/api/agent-confirm")[1]["items"]])
        st, d = self.req("POST", "/api/agent-confirm/decide", {"id": d["confirm_id"], "op": "approve"})
        self.assertEqual((st, d["status"]), (200, "done"), d)
        st, d = self.req("POST", "/api/agent/plugins/call", {"capability": "visit_log.list", "params": {}}, agent=True)
        self.assertEqual((st, len(d["items"])), (200, 3), d)

        # 停用：规则失效并暂停、能力注销
        st, d = self.req("POST", "/api/plugin-admin/disable", {"id": "visit_log"})
        self.assertTrue(d["ok"], d)
        rr = rules.get_rule(r["id"])
        self.assertEqual((rr["enabled"], rr["paused"]), (False, "invalid"))
        self.assertTrue(caps.get("visit_log.add") is None)
        st, d = self.req("GET", "/api/calendar/events?from=%s&to=%s" % (today, today))
        self.assertFalse([e for e in d["events"] if e["source"] == "visit_log"])
        rules.delete(r["id"])


if __name__ == "__main__":
    unittest.main()
