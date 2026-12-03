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
"""「让 Agent 分叉」：全量导图作上下文，服务端只接受在 focus 节点下新增子节点。"""
import json
import shutil
import math
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from wbcore import mindmap as store
from wbcore.chat import CHAT_AGENTS
from packs.mindmap import agent as mm_agent
from packs.mindmap import tasks as mm_tasks

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT, MARKET, PRODUCT, CHANNEL = "a" * 32, "b" * 32, "c" * 32, "d" * 32
RID = "e" * 32


def hexid(i):
    return "%032x" % (0x1000 + i)


def overlaps(a, b):
    return abs(a["x"] - b["x"]) < 240 and abs(a["y"] - b["y"]) < 92


class ForkBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-mindmap-fork-test-")
        cls.old_paths = (store.MINDMAP_DIR, store.MINDMAP_FILE, store.MINDMAP_LOCK)
        store.MINDMAP_DIR = cls.temp.name
        store.MINDMAP_FILE = os.path.join(cls.temp.name, "mindmap.json")
        store.MINDMAP_LOCK = os.path.join(cls.temp.name, "mindmap.lock")

    @classmethod
    def tearDownClass(cls):
        store.MINDMAP_DIR, store.MINDMAP_FILE, store.MINDMAP_LOCK = cls.old_paths
        cls.temp.cleanup()

    def setUp(self):
        for name in os.listdir(self.temp.name):
            path = os.path.join(self.temp.name, name)
            if os.path.isfile(path):
                os.remove(path)
            elif os.path.isdir(path):      # data/mindmaps/（多张导图）、mindmap_undo/
                shutil.rmtree(path)
        self.a1 = CHAT_AGENTS[0][0]

    def seed(self, extra_nodes=(), extra_edges=()):
        nodes = [
            {"id": ROOT, "text": "年度计划", "x": 600, "y": 400, "color": "teal"},
            {"id": MARKET, "text": "市场拓展", "x": 900, "y": 400, "color": "blue"},
            {"id": PRODUCT, "text": "产品升级", "x": 300, "y": 400, "color": "amber"},
            {"id": CHANNEL, "text": "线上渠道", "x": 1180, "y": 400, "color": "blue"},
        ] + list(extra_nodes)
        edges = [{"from": ROOT, "to": MARKET}, {"from": ROOT, "to": PRODUCT},
                 {"from": MARKET, "to": CHANNEL}] + list(extra_edges)
        current = store.mindmap_load()
        return store.mindmap_save({"schema_version": 1, "revision": current["revision"], "title": "经营导图",
                                   "nodes": nodes, "edges": edges})

    def selection(self, focus=None, request_id=RID, **focus_changes):
        payload = {"request_id": request_id, "base_revision": store.mindmap_load()["revision"],
                   "agents": [self.a1],
                   "sources": {"map": True, "records": [], "notes": [], "todos": [],
                               "private_chats": [], "groups": []}}
        if focus is not False:
            value = {"node_id": focus or MARKET, "direction": "按客户类型拆", "count_min": 3,
                     "count_max": 5, "depth": 1}
            value.update(focus_changes)
            payload["focus"] = value
        return payload

    def request_text(self, selection):
        with patch.object(mm_agent, "chat_load", side_effect=AssertionError("unselected chat read")):
            preview = mm_agent.build_preview(selection)
        return preview["previews"][0]["prompt"]

    def messages(self, prompt, operations, revision=None):
        revision = store.mindmap_load()["revision"] if revision is None else revision
        proposal = {"request_id": RID, "base_revision": revision, "summary": "按客户类型分叉", "operations": operations}
        return [{"id": 201, "from": "user", "text": prompt},
                {"id": 202, "from": self.a1, "text": json.dumps(proposal, ensure_ascii=False)}]

    def parse(self, operations, **focus_changes):
        prompt = self.request_text(self.selection(**focus_changes))
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, operations)):
            return mm_agent.parse_proposal(self.a1, RID)

    @staticmethod
    def branch(nid, text, parent=MARKET, x=None, y=None, color=None):
        node = {"id": nid, "text": text}
        if x is not None:
            node["x"], node["y"] = x, y
        if color:
            node["color"] = color
        return [{"op": "add_node", "node": node}, {"op": "add_edge", "from": parent, "to": nid}]


class MindMapForkTest(ForkBase):
    def test_legacy_request_without_focus_is_unchanged(self):
        self.seed()
        legacy = self.selection(focus=False)
        with patch.object(mm_agent, "chat_load", side_effect=AssertionError("unselected chat read")):
            preview = mm_agent.build_preview(legacy)
        prompt = preview["previews"][0]["prompt"]
        self.assertNotIn("MINDMAP_FORK", prompt)
        self.assertNotIn("kind", preview)
        expected = mm_agent._request_prompt(RID, self.a1, preview["base_revision"], {
            "current_map": store.mindmap_load(), "work_records": [], "notes": [], "calendar_items": [],
            "private_chats": [], "group_chats": []})
        self.assertEqual(prompt, expected, "旧格式请求的提示词必须逐字不变")
        # 旧格式回复：仍可使用 update/delete 等全部操作
        ops = [{"op": "update_node", "id": PRODUCT, "changes": {"text": "产品 2.0"}},
               {"op": "delete_node", "id": CHANNEL}]
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops)):
            result = mm_agent.parse_proposal(self.a1, RID)
            self.assertEqual(result["status"], "ready", result)
            self.assertNotIn("kind", result)
            applied = mm_agent.apply_selected(self.a1, RID, [0, 1])
        self.assertEqual(len(applied["map"]["nodes"]), 3)
        # 严格键校验：多余的键仍然拒绝
        bad = dict(legacy, extra=True)
        with self.assertRaisesRegex(ValueError, "建议请求格式不正确"):
            mm_agent.build_preview(bad)

    def test_focus_field_is_strictly_validated(self):
        self.seed()
        cases = [
            ({"count_max": 21}, "1–20"), ({"count_min": 6, "count_max": 4}, "1–20"), ({"count_min": 0}, "1–20"),
            ({"count_min": True}, "1–20"), ({"depth": 4}, "1–3 层"), ({"depth": 0}, "1–3 层"), ({"depth": "1"}, "1–3 层"),
            ({"direction": "向" * 201}, "200"), ({"direction": None}, "方向格式"), ({"node_id": "x"}, "编号格式"),
        ]
        for changes, msg in cases:
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, msg):
                    mm_agent.build_preview(self.selection(**changes))
        extra = self.selection()
        extra["focus"]["color"] = "teal"
        with self.assertRaisesRegex(ValueError, "分叉设置格式不正确"):
            mm_agent.build_preview(extra)
        no_map = self.selection()
        no_map["sources"]["map"] = False
        no_map["sources"]["notes"] = ["1"]
        with self.assertRaisesRegex(ValueError, "必须带上整张导图"):
            mm_agent.build_preview(no_map)
        with self.assertRaisesRegex(ValueError, "已不存在"):
            mm_agent.build_preview(self.selection(focus="f" * 32))
        # 放宽后的边界：20 个、3 层都能发
        self.assertIn("[MINDMAP_FORK:%s:3:20:20]" % MARKET,
                      self.request_text(self.selection(depth=3, count_min=20, count_max=20, request_id="2" * 32)))
        # 方向可以留空、200 字以内
        self.assertIn("MINDMAP_FORK", self.request_text(self.selection(direction="")))
        self.assertIn("MINDMAP_FORK", self.request_text(self.selection(direction="向" * 200)))

    def test_fork_prompt_carries_full_map_focus_path_children_and_limits(self):
        self.seed()
        prompt = self.request_text(self.selection(depth=2, count_min=2, count_max=4))
        self.assertIn("[MINDMAP_SUGGESTION:%s:%s:" % (RID, self.a1), prompt)
        self.assertIn("[MINDMAP_FORK:%s:2:2:4]" % MARKET, prompt)
        ctx = json.loads(prompt.split("本次上下文 JSON：\n", 1)[1])
        self.assertEqual(ctx["current_map"], store.mindmap_load(), "整张导图全量发送")
        fork = ctx["fork"]
        self.assertEqual(fork["focus_node"], {"id": MARKET, "text": "市场拓展"})
        self.assertEqual(fork["path_from_root"], ["年度计划", "市场拓展"])
        self.assertEqual(fork["existing_children"], ["线上渠道"])
        self.assertEqual(fork["direction"], "按客户类型拆")
        self.assertEqual(fork["count"], {"min": 2, "max": 4})
        self.assertEqual(fork["depth"], 2)
        for text in ("只能用 add_node 和 add_edge", "不得修改、删除或连接 focus_node 以外的任何已有节点",
                     "最多分 2 层", "第一层新分支 2–4 个"):
            self.assertIn(text, prompt)
        self.assertNotIn("整份建议都会被拒绝", prompt)
        self.assertIn("违反规则的操作会被直接丢弃", prompt)
        self.assertIn("新增节点总数不超过 60 个", prompt)
        self.assertNotIn("最多 3 个", prompt)
        one = self.request_text(self.selection(request_id="1" * 32))
        self.assertIn("只分 1 层", one)
        self.assertIn("新增节点总数不超过 5 个", one)
        three = self.request_text(self.selection(request_id="3" * 32, depth=3, count_min=10, count_max=15))
        self.assertIn("最多分 3 层", three)
        self.assertIn("第一层新分支 10–15 个", three)

    def assert_dropped(self, result, count, *reasons):
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(result["kind"], "fork")
        dropped = result["fork"]["dropped"]
        self.assertEqual(dropped["count"], count, dropped)
        self.assertLessEqual(len(dropped["reasons"]), 5)
        joined = "；".join(dropped["reasons"])
        for reason in reasons:
            self.assertIn(reason, joined)
        for op in result["operations"]:
            self.assertIn(op["op"], ("add_node", "add_edge"), "越界操作永远不能进入候选")

    def test_out_of_scope_operations_are_dropped_and_reported(self):
        self.seed()
        n1, n2, n3, n4, n5, n6 = (hexid(i) for i in range(6))
        good = self.branch(n1, "大客户") + self.branch(n2, "中小客户")
        # (操作, 丢弃条数, 原因关键字)
        cases = {
            "update_node": (good + [{"op": "update_node", "id": PRODUCT, "changes": {"text": "x"}}], 1, "不允许「修改节点」"),
            "delete_node": (good + [{"op": "delete_node", "id": CHANNEL}], 1, "不允许「删除节点」"),
            "set_title": (good + [{"op": "set_title", "title": "改名"}], 1, "不允许「修改导图标题」"),
            "delete_edge": (good + [{"op": "delete_edge", "from": MARKET, "to": CHANNEL}], 1, "不允许「删除连线」"),
            "edge_to_old": (good + [{"op": "add_edge", "from": n1, "to": PRODUCT}], 1, "不允许连到已有节点「产品升级」"),
            "edge_from_other_old": (good + self.branch(n3, "旁支", parent=PRODUCT), 2, "不能从已有节点「产品升级」连出"),
            "edge_from_root_to_new": (good + self.branch(n3, "根下", parent=ROOT), 2, "不能从已有节点「年度计划」连出"),
            "edge_into_focus": (good + [{"op": "add_edge", "from": n1, "to": MARKET}], 1, "不允许连到已有节点「市场拓展」"),
            "too_many": (sum((self.branch(hexid(i), "分支%d" % i) for i in range(6)), []), 2, "第一层分支超过所选上限 5 个"),
            "too_deep": (good + self.branch(n3, "第二层", parent=n1), 2, "超过所选的 1 层"),
            "orphan": (good + [{"op": "add_node", "node": {"id": n3, "text": "孤立"}}], 1, "孤立节点"),
            "cycle": (good + [{"op": "add_node", "node": {"id": n3, "text": "环A"}},
                              {"op": "add_node", "node": {"id": n4, "text": "环B"}},
                              {"op": "add_edge", "from": n3, "to": n4}, {"op": "add_edge", "from": n4, "to": n3}], 4, "连成了环"),
            "two_parents": (good + [{"op": "add_edge", "from": n2, "to": n1}], 1, "只能有一个上级"),
            "id_clash_old": (good + [{"op": "add_node", "node": {"id": CHANNEL, "text": "重复"}},
                                     {"op": "add_edge", "from": MARKET, "to": CHANNEL}], 2, "已有节点重复"),
            "id_clash_new": (good + [{"op": "add_node", "node": {"id": n1, "text": "又一个大客户"}}], 1, "本次其他新节点重复"),
            "unknown_field": (good + [{"op": "add_node", "node": {"id": n3, "text": "x", "icon": "y"}},
                                      {"op": "add_edge", "from": MARKET, "to": n3}], 2, "新增节点格式不正确"),
            "bad_color": (good + self.branch(n3, "x", color="black"), 2, "颜色不受支持"),
            "garbage": (good + ["oops", {"op": 3}], 2, "操作格式不正确"),
        }
        for name, (ops, count, msg) in cases.items():
            with self.subTest(name=name):
                result = self.parse(ops)
                self.assert_dropped(result, count, msg)
                kept = [it["text"] for it in result["fork"]["items"]]
                if name != "too_many":
                    self.assertEqual(kept[:2], ["大客户", "中小客户"], "合法分支照常保留")
                else:
                    self.assertEqual(kept, ["分支%d" % i for i in range(5)])
        # 一条合法分支都不剩才报错
        only_bad = [{"op": "update_node", "id": PRODUCT, "changes": {"text": "x"}}, {"op": "delete_node", "id": CHANNEL}]
        result = self.parse(only_bad)
        self.assertEqual(result["status"], "invalid", result)
        self.assertIn("没有一条合法的新增分支", result["msg"])
        self.assertIn("不允许「修改节点」", result["msg"])
        self.assertIn("没有给出任何新增子节点", self.parse([])["msg"])
        # 两层：第三层被丢弃；没有「每个分支最多 3 个」限制了
        deep = good + self.branch(n3, "二层", parent=n1) + self.branch(n4, "三层", parent=n3)
        self.assert_dropped(self.parse(deep, depth=2), 2, "超过所选的 2 层")
        wide = good + sum((self.branch(hexid(10 + i), "细%d" % i, parent=n1) for i in range(8)), [])
        result = self.parse(wide, depth=2)
        self.assert_dropped(result, 0)
        self.assertEqual(result["fork"]["dropped"]["reasons"], [])
        self.assertEqual(len(result["fork"]["items"]), 10)
        # 第一层超量：后面的第一层连同它的子节点一起丢
        first_over = sum((self.branch(hexid(i), "分支%d" % i) for i in range(3)), [])
        result = self.parse(first_over + self.branch(n5, "x", parent=hexid(2)), depth=2, count_min=1, count_max=2)
        self.assert_dropped(result, 4, "第一层分支超过所选上限 2 个", "上级分支已被忽略")
        # 少于最少值：照常接受，不提示
        result = self.parse(self.branch(n1, "只有一个"), count_min=3, count_max=5)
        self.assert_dropped(result, 0)
        self.assertEqual(len(result["fork"]["items"]), 1)
        # 原因摘要最多 5 条，同类合并计数
        many = good + [{"op": "update_node", "id": PRODUCT, "changes": {"text": "x"}},
                       {"op": "update_node", "id": ROOT, "changes": {"text": "y"}},
                       {"op": "delete_node", "id": CHANNEL}, {"op": "set_title", "title": "t"},
                       {"op": "delete_edge", "from": ROOT, "to": MARKET}, {"op": "add_edge", "from": n1, "to": ROOT},
                       {"op": "add_node", "node": {"id": n6, "text": "孤立"}}]
        result = self.parse(many)
        self.assert_dropped(result, 7, "不允许「修改节点」（update_node）（2 条）")
        self.assertEqual(len(result["fork"]["dropped"]["reasons"]), 5)

    def test_mixed_reply_apply_never_lets_dropped_ops_through(self):
        self.seed()
        n1, n2, n3 = hexid(1), hexid(2), hexid(3)
        ops = ([{"op": "delete_node", "id": CHANNEL}] + self.branch(n1, "大客户")
               + [{"op": "update_node", "id": ROOT, "changes": {"text": "被篡改"}}]
               + self.branch(n2, "中小客户") + [{"op": "add_edge", "from": n2, "to": PRODUCT}]
               + self.branch(n3, "越级", parent=PRODUCT))
        prompt = self.request_text(self.selection())
        before = store.mindmap_load()
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops)):
            result = mm_agent.parse_proposal(self.a1, RID)
            self.assert_dropped(result, 5, "不允许「删除节点」", "不允许「修改节点」", "不允许连到已有节点", "不能从已有节点")
            self.assertEqual(len(result["operations"]), 4)
            with self.assertRaisesRegex(ValueError, "建议选择项无效"):
                mm_agent.apply_selected(self.a1, RID, [0, 1, 2, 4])
            applied = mm_agent.apply_selected(self.a1, RID, [0, 1, 2, 3])
        new_map = applied["map"]
        for old in before["nodes"]:
            self.assertIn(old, new_map["nodes"], "已有节点一个字都不能动")
        for edge in before["edges"]:
            self.assertIn(edge, new_map["edges"])
        self.assertEqual(len(new_map["nodes"]), len(before["nodes"]) + 2)
        self.assertEqual(len(new_map["edges"]), len(before["edges"]) + 2)
        self.assertNotIn({"from": n2, "to": PRODUCT}, new_map["edges"])

    def test_three_layers_layout_and_apply(self):
        self.seed()
        ops, ids = [], []
        for i in range(4):
            a = hexid(i)
            ops += self.branch(a, "一层%d" % i)
            for j in range(3):
                b = hexid(10 + i * 3 + j)
                ops += self.branch(b, "二层%d-%d" % (i, j), parent=a)
                for k in range(2):
                    c = hexid(100 + (i * 3 + j) * 2 + k)
                    ops += self.branch(c, "三层%d-%d-%d" % (i, j, k), parent=b)
        ops += self.branch(hexid(500), "四层", parent=hexid(100))
        prompt = self.request_text(self.selection(depth=3))
        self.assertIn("[MINDMAP_FORK:%s:3:3:5]" % MARKET, prompt)
        self.assertIn("最多分 3 层", prompt)
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops)):
            result = mm_agent.parse_proposal(self.a1, RID)
            self.assert_dropped(result, 2, "超过所选的 3 层")
            items = result["fork"]["items"]
            self.assertEqual([it["depth"] for it in items], [1] * 4 + [2] * 12 + [3] * 24)
            current = store.mindmap_load()
            everything = current["nodes"] + [op["node"] for op in result["operations"] if op["op"] == "add_node"]
            for i, a in enumerate(everything):
                self.assertTrue(110 <= a["x"] <= 4890 and 36 <= a["y"] <= 4964)
                for b in everything[i + 1:]:
                    self.assertFalse(overlaps(a, b), (a, b))
            pos = {n["id"]: n for n in everything}
            f = pos[MARKET]
            for it in items:
                if it["depth"] >= 2:
                    p, c = pos[it["parent"]], pos[it["id"]]
                    self.assertGreater(math.hypot(c["x"] - f["x"], c["y"] - f["y"]),
                                       math.hypot(p["x"] - f["x"], p["y"] - f["y"]), "第 2/3 层继续向外展开")
            # 只勾第三层而不勾上级：拒绝
            leaf = next(it for it in items if it["depth"] == 3)
            with self.assertRaisesRegex(ValueError, "必须同时勾选它的上级分支"):
                mm_agent.apply_selected(self.a1, RID, leaf["indexes"])
            applied = mm_agent.apply_selected(self.a1, RID, list(range(len(result["operations"]))))
        self.assertEqual(len(applied["map"]["nodes"]), 4 + 40)

    def test_twenty_first_layer_and_sixty_node_cap(self):
        self.seed()
        # 20 个第一层，全部保留、不重叠
        ops = sum((self.branch(hexid(i), "分支%d" % i) for i in range(20)), [])
        result = self.parse(ops, count_min=15, count_max=20)
        self.assert_dropped(result, 0)
        self.assertEqual(len(result["fork"]["items"]), 20)
        everything = store.mindmap_load()["nodes"] + [op["node"] for op in result["operations"] if op["op"] == "add_node"]
        for i, a in enumerate(everything):
            for b in everything[i + 1:]:
                self.assertFalse(overlaps(a, b), (a, b))
        # 21 个时第 21 个被丢
        ops21 = ops + self.branch(hexid(20), "分支20")
        self.assert_dropped(self.parse(ops21, count_min=20, count_max=20), 2, "第一层分支超过所选上限 20 个")
        # 两层共 70 个新节点：保留前 60 个（先保第一层），其余丢弃
        big = list(ops)
        for i in range(50):
            big += self.branch(hexid(100 + i), "细%d" % i, parent=hexid(i % 20))
        self.assertEqual(len(big), 140)
        result = self.parse(big, depth=2, count_min=20, count_max=20)
        self.assert_dropped(result, 20, "新增节点超过本次上限 60 个")
        items = result["fork"]["items"]
        self.assertEqual(len(items), 60)
        self.assertEqual(sum(1 for it in items if it["depth"] == 1), 20)
        everything = store.mindmap_load()["nodes"] + [op["node"] for op in result["operations"] if op["op"] == "add_node"]
        for i, a in enumerate(everything):
            for b in everything[i + 1:]:
                self.assertFalse(overlaps(a, b), (a, b))
        # 操作条数超过 150：整份拒绝（防止超大回复）
        huge = big + [{"op": "set_title", "title": "x"}] * 11
        self.assertEqual(len(huge), 151)
        result = self.parse(huge, depth=2, count_min=20, count_max=20)
        self.assertEqual(result["status"], "invalid")
        self.assertIn("超过上限 150 条", result["msg"])
        # 导图本身快满了：按剩余容量截断
        store_nodes = [{"id": hexid(900 + i), "text": "旧%d" % i, "x": 100 + (i % 10) * 300, "y": 3000 + (i // 10) * 150,
                        "color": "teal"} for i in range(114)]
        self.seed(extra_nodes=store_nodes)
        result = self.parse(sum((self.branch(hexid(i), "分支%d" % i) for i in range(8)), []), count_max=8)
        self.assert_dropped(result, 12, "导图节点或连线数量已达上限")
        self.assertEqual(len(result["fork"]["items"]), 2)

    def test_legacy_fork_marker_still_parses(self):
        self.seed()
        n1, n2, n3 = hexid(1), hexid(2), hexid(3)
        rev = store.mindmap_load()["revision"]
        # 旧版任务里只有 1|2 层、1–8 个的标记，正文是旧版提示词
        for depth, lo, hi in ((1, 3, 5), (2, 2, 4), (2, 8, 8)):
            with self.subTest(depth=depth, lo=lo, hi=hi):
                ctx = {"fork": {"focus_node": {"id": MARKET, "text": "市场拓展"}}}
                text = ("[MINDMAP_SUGGESTION:%s:%s:%d]\n[MINDMAP_FORK:%s:%d:%d:%d]\n旧版提示词……\n本次上下文 JSON：\n%s"
                        % (RID, self.a1, rev, MARKET, depth, lo, hi, json.dumps(ctx, ensure_ascii=False)))
                info = mm_agent._fork_from_request({"text": text})
                self.assertEqual(info, {"node_id": MARKET, "depth": depth, "count_min": lo, "count_max": hi, "text": "市场拓展"})
                ops = self.branch(n1, "大客户") + self.branch(n2, "中小客户") + self.branch(n3, "华南", parent=n1)
                with patch.object(mm_agent, "chat_load", return_value=self.messages(text, ops)):
                    result = mm_agent.parse_proposal(self.a1, RID)
                self.assertEqual(result["status"], "ready", result)
                self.assertEqual(result["focus"]["text"], "市场拓展")
                self.assertEqual(result["fork"]["depth"], depth)
                self.assertEqual(len(result["fork"]["items"]), 3 if depth == 2 else 2)
                self.assertEqual(result["fork"]["dropped"]["count"], 0 if depth == 2 else 2)
        # 新标记：3 层、20 个
        info = mm_agent._fork_from_request({"text": "[MINDMAP_FORK:%s:3:15:20]" % MARKET})
        self.assertEqual((info["depth"], info["count_min"], info["count_max"]), (3, 15, 20))
        self.assertIsNone(mm_agent._fork_from_request({"text": "[MINDMAP_FORK:%s:4:1:2]" % MARKET}))

    def test_fork_markers_are_only_recognized_in_protocol_header(self):
        self.seed()
        prompt = self.request_text(self.selection(depth=2, count_min=2, count_max=4))
        info = mm_agent._fork_from_request({"text": prompt})
        self.assertEqual((info["node_id"], info["depth"], info["count_min"], info["count_max"]),
                         (MARKET, 2, 2, 4))

        legacy = "[MINDMAP_FORK:%s:2:2:4]\n旧版分叉提示词" % MARKET
        self.assertEqual(mm_agent._fork_from_request({"text": legacy})["node_id"], MARKET)

        marker = "[MINDMAP_FORK:%s:2:2:4]" % MARKET
        quoted = "用户引用的普通文本：\n> " + marker + "\n请解释这段文字"
        self.assertIsNone(mm_agent._fork_from_request({"text": quoted}))
        displaced = "普通文本\n" + prompt
        self.assertIsNone(mm_agent._fork_from_request({"text": displaced}))
        wrong_second_line = "[MINDMAP_SUGGESTION:%s:%s:0]\n引用：%s" % (RID, self.a1, marker)
        self.assertIsNone(mm_agent._fork_from_request({"text": wrong_second_line}))

    def test_server_layout_fans_away_from_parent_without_overlap(self):
        crowd = [{"id": hexid(100 + i), "text": "已有%d" % i, "x": 1150 + (i % 3) * 120, "y": 250 + (i // 3) * 100,
                  "color": "rose"} for i in range(6)]
        self.seed(extra_nodes=crowd)
        new = [hexid(i) for i in range(5)]
        ops = sum((self.branch(nid, "分支%d" % i, x=900, y=400) for i, nid in enumerate(new)), [])  # Agent 给的坐标全部压在 focus 上
        result = self.parse(ops)
        self.assertEqual(result["status"], "ready", result)
        current = store.mindmap_load()
        focus = next(n for n in current["nodes"] if n["id"] == MARKET)
        parent = next(n for n in current["nodes"] if n["id"] == ROOT)
        added = [op["node"] for op in result["operations"] if op["op"] == "add_node"]
        self.assertEqual([n["id"] for n in added], new, "保持 Agent 给出的顺序")
        for i, node in enumerate(added):
            self.assertEqual(node["color"], "blue", "颜色默认继承 focus")
            self.assertTrue(110 <= node["x"] <= 4890 and 36 <= node["y"] <= 4964)
            for other in current["nodes"]:
                self.assertFalse(overlaps(node, other), (node, other))
            for other in added[i + 1:]:
                self.assertFalse(overlaps(node, other), (node, other))
            # 往远离上级的方向展开：与「上级→focus」方向的夹角小于 90°
            dot = (node["x"] - focus["x"]) * (focus["x"] - parent["x"]) + (node["y"] - focus["y"]) * (focus["y"] - parent["y"])
            self.assertGreater(dot, 0, node)
        # 显式颜色可覆盖默认
        self.assertEqual(self.parse(self.branch(new[0], "红色", color="rose"))["operations"][0]["node"]["color"], "rose")

    def test_root_focus_and_second_layer_layout_do_not_overlap(self):
        self.seed()
        n = [hexid(i) for i in range(12)]
        ops = []
        for i in range(4):
            ops += self.branch(n[i], "一层%d" % i, parent=ROOT)
            for j in range(2):
                ops += self.branch(n[4 + i * 2 + j], "二层%d-%d" % (i, j), parent=n[i])
        prompt = self.request_text(self.selection(focus=ROOT, depth=2, count_min=3, count_max=5))
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops)):
            result = mm_agent.parse_proposal(self.a1, RID)
            self.assertEqual(result["status"], "ready", result)
            self.assertEqual(result["focus"]["text"], "年度计划")
            items = result["fork"]["items"]
            self.assertEqual([it["depth"] for it in items], [1] * 4 + [2] * 8)
            everything = store.mindmap_load()["nodes"] + [op["node"] for op in result["operations"] if op["op"] == "add_node"]
            for i, a in enumerate(everything):
                for b in everything[i + 1:]:
                    self.assertFalse(overlaps(a, b), (a, b))
            # 第二层远离 focus：离 focus 比它的第一层上级更远
            pos = {node["id"]: node for node in everything}
            for it in items:
                if it["depth"] == 2:
                    p, c, f = pos[it["parent"]], pos[it["id"]], pos[ROOT]
                    self.assertGreater(math.hypot(c["x"] - f["x"], c["y"] - f["y"]), math.hypot(p["x"] - f["x"], p["y"] - f["y"]))
            applied = mm_agent.apply_selected(self.a1, RID, list(range(len(result["operations"]))))
        self.assertEqual(len(applied["map"]["nodes"]), 16)

    def test_layout_on_crowded_canvas_still_finds_free_spots(self):
        grid = [{"id": hexid(200 + i), "text": "格%d" % i, "x": 300 + (i % 10) * 250, "y": 200 + (i // 10) * 100,
                 "color": "teal"} for i in range(100)]
        self.seed(extra_nodes=grid)
        ops = sum((self.branch(hexid(i), "新%d" % i) for i in range(8)), [])
        result = self.parse(ops, count_max=8)
        self.assertEqual(result["status"], "ready", result)
        allnodes = store.mindmap_load()["nodes"] + [op["node"] for op in result["operations"] if op["op"] == "add_node"]
        for i, a in enumerate(allnodes[-8:]):
            for b in allnodes:
                if b is not a:
                    self.assertFalse(overlaps(a, b), (a, b))

    def test_apply_subset_and_undo(self):
        self.seed()
        n1, n2, n3 = hexid(1), hexid(2), hexid(3)
        ops = self.branch(n1, "大客户") + self.branch(n2, "中小客户") + self.branch(n3, "大客户-华南", parent=n1)
        prompt = self.request_text(self.selection(depth=2))
        before = store.mindmap_load()
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops)):
            result = mm_agent.parse_proposal(self.a1, RID)
            items = {it["text"]: it for it in result["fork"]["items"]}
            with self.assertRaisesRegex(ValueError, "须一起勾选"):
                mm_agent.apply_selected(self.a1, RID, [items["大客户"]["indexes"][0]])
            with self.assertRaisesRegex(ValueError, "必须同时勾选它的上级分支"):
                mm_agent.apply_selected(self.a1, RID, items["大客户-华南"]["indexes"])
            with self.assertRaisesRegex(ValueError, "请至少选择一项建议"):
                mm_agent.apply_selected(self.a1, RID, [])
            picked = items["大客户"]["indexes"] + items["大客户-华南"]["indexes"]
            applied = mm_agent.apply_selected(self.a1, RID, list(reversed(picked)))
        new_map = applied["map"]
        self.assertEqual(new_map["revision"], before["revision"] + 1)
        self.assertEqual({n["text"] for n in new_map["nodes"]} - {n["text"] for n in before["nodes"]}, {"大客户", "大客户-华南"})
        self.assertIn({"from": MARKET, "to": n1}, new_map["edges"])
        self.assertIn({"from": n1, "to": n3}, new_map["edges"])
        for old in before["nodes"]:
            self.assertIn(old, new_map["nodes"], "已有节点一个字都不能动")
        self.assertTrue(mm_agent.undo_status()["available"])
        undone = mm_agent.undo_last()["map"]
        self.assertEqual(undone["nodes"], before["nodes"])
        self.assertEqual(undone["edges"], before["edges"])

    def test_revision_conflict_and_deleted_focus(self):
        self.seed()
        ops = self.branch(hexid(1), "大客户")
        prompt = self.request_text(self.selection())
        base_rev = store.mindmap_load()["revision"]
        # 其他人改了别的地方：和原来一样按 stale / 409 处理
        current = store.mindmap_load()
        store.mindmap_save(dict(current, title="别处改了标题"))
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops, revision=base_rev)):
            self.assertEqual(mm_agent.parse_proposal(self.a1, RID)["status"], "stale")
            with self.assertRaises(store.MindMapConflict):
                mm_agent.apply_selected(self.a1, RID, [0, 1])
        # focus 被删：清楚的中文报错
        current = store.mindmap_load()
        store.mindmap_save(dict(current, nodes=[n for n in current["nodes"] if n["id"] not in (MARKET, CHANNEL)],
                                edges=[e for e in current["edges"] if MARKET not in (e["from"], e["to"])]))
        with patch.object(mm_agent, "chat_load", return_value=self.messages(prompt, ops, revision=base_rev)):
            result = mm_agent.parse_proposal(self.a1, RID)
            self.assertEqual(result["status"], "invalid")
            self.assertTrue(result["focus_missing"])
            self.assertIn("要分叉的节点「市场拓展」在发起请求后已被删除", result["msg"])
            with self.assertRaisesRegex(ValueError, "已被删除"):
                mm_agent.apply_selected(self.a1, RID, [0, 1])

    def test_tasks_and_notice_show_fork_label(self):
        self.seed()
        selection = self.selection()
        with patch.object(mm_agent, "chat_load", side_effect=AssertionError("unselected chat read")):
            preview = mm_agent.build_preview(selection)
        with patch.object(mm_agent, "agent_unreplied", return_value=[]), \
             patch.object(mm_agent, "chat_append", return_value=301) as append:
            sent = mm_agent.send_requests({"selection": selection, "preview_hash": preview["preview_hash"]})
        self.assertEqual(sent["kind"], "fork")
        self.assertEqual(sent["focus"], {"id": MARKET, "text": "市场拓展"})
        self.assertIn("[MINDMAP_FORK:", append.call_args[0][2])
        mm_tasks.record(sent)
        mm_tasks.record({"request_id": "9" * 32, "base_revision": 0, "sent": [{"agent": self.a1, "name": "甲"}]})
        prompt = preview["previews"][0]["prompt"]
        replies = {RID: self.messages(prompt, self.branch(hexid(1), "大客户")),
                   "9" * 32: [{"id": 1, "from": "user", "text": "[MINDMAP_SUGGESTION:%s:%s:0] x" % ("9" * 32, self.a1)}]}
        with patch.object(mm_agent, "chat_load", return_value=replies[RID]):
            rows = {t["request_id"]: t for t in mm_tasks.list_tasks(mm_agent)}
            self.assertEqual(rows[RID]["label"], "分叉：市场拓展")
            self.assertEqual(rows[RID]["kind"], "fork")
            self.assertEqual(rows["9" * 32]["label"], "")
            said = []
            mm_tasks.tick(mm_agent, said.append)
        fork_notice = [x for x in said if "分叉：市场拓展" in x]
        self.assertEqual(len(fork_notice), 1, said)
        self.assertIn("1 份可审核", fork_notice[0])
        self.assertEqual(mm_tasks.label({"kind": "fork", "focus_text": "长" * 60}), "分叉：" + "长" * 39 + "…")


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class MindMapForkBrowserTest(ForkBase):
    """右键 / 长按出菜单，弹窗能提交；用伪造的 Agent 回复走完审核与应用。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import app
        from wbcore.plugins import packs as ext_module
        cls.app, cls.ext = app, ext_module
        cls.token = "mindmap-fork-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.pack_patch = patch.object(ext_module, "_packs_state", return_value={"mindmap": True})
        cls.pack_patch.start()
        ext_module._enabled_cache["map"] = None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port
        cls.shots = os.environ.get("MM_SHOTS_DIR", "")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        cls.app._SESSIONS.pop(cls.token, None)
        cls.pack_patch.stop()
        cls.ext._enabled_cache["map"] = None
        super().tearDownClass()

    def shot(self, page, name, **kw):
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            page.screenshot(path=os.path.join(self.shots, name), **kw)

    def open_page(self, p, **ctx):
        browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
        context = browser.new_context(**ctx)
        context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
        page = context.new_page()
        page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1", wait_until="domcontentloaded")
        page.wait_for_selector('.mm-node[data-id="%s"]' % MARKET, timeout=10000)
        page.wait_for_selector(".mm-agent-check", timeout=10000)
        page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=10000)
        return browser, page

    def test_desktop_context_menu_fork_dialog_submit_apply_undo(self):
        from wbcore import chat as chat_service
        self.seed()
        aid = self.a1
        before = len(chat_service.chat_load(aid))
        with sync_playwright() as p:
            browser, page = self.open_page(p, viewport={"width": 1280, "height": 900})
            page.click("#mmFit")
            self.assertTrue(page.locator("#mmForkBtn").is_disabled(), "没选节点时工具栏分叉按钮不可用")
            page.locator('.mm-node[data-id="%s"]' % MARKET).click(button="right")
            menu = page.locator("#mmCtxMenu")
            menu.wait_for(state="visible", timeout=3000)
            self.assertIn("让 Agent 分叉", menu.inner_text())
            self.assertIn("市场拓展", page.locator("#mmCtxTitle").inner_text())
            box = menu.bounding_box()
            self.assertTrue(box["x"] >= 0 and box["y"] >= 0 and box["x"] + box["width"] <= 1280 and box["y"] + box["height"] <= 900)
            self.shot(page, "mm_fork_1_context_menu_desktop.png")
            page.keyboard.press("Escape")
            self.assertFalse(menu.is_visible())
            page.locator('.mm-node[data-id="%s"]' % MARKET).click(button="right")
            page.locator('#mmCtxMenu [data-act="fork"]').click()
            page.wait_for_selector("#mmForkMask.open", timeout=3000)
            page.wait_for_timeout(500)   # WBPop 弹出动画结束
            self.assertTrue(page.evaluate("!!window.WBPop"), "弹窗沿用全站 WBPop")
            self.assertIn("市场拓展", page.locator("#mmForkTitle").inner_text())
            self.assertIn("年度计划 › 市场拓展", page.locator("#mmForkPath").inner_text())
            self.assertEqual(page.locator(".mm-fork-agent-check:checked").count(), 1)
            page.fill("#mmForkDir", "按客户类型拆分")
            self.assertEqual(page.locator("#mmForkDirCount").inner_text(), "7")
            self.assertEqual(page.locator("#mmForkCount").input_value(), "3-5")
            page.locator('input[name="mmForkDepth"][value="2"]').check()
            self.shot(page, "mm_fork_2_dialog_desktop.png")
            page.click("#mmForkPreviewBtn")
            page.wait_for_selector("#mmForkPreview .mm-preview-card", timeout=8000)
            prompt = page.locator("#mmForkPreview .mm-prompt").first.text_content()
            self.assertIn("[MINDMAP_FORK:%s:2:3:5]" % MARKET, prompt)
            self.assertIn("按客户类型拆分", prompt)
            self.assertFalse(page.locator("#mmForkSendBtn").is_disabled())
            page.click("#mmForkSendBtn")
            page.wait_for_selector("#mmForkMask:not(.open)", state="attached", timeout=5000)
            page.wait_for_selector(".mm-result-card h3:has-text('分叉：市场拓展')", timeout=5000)
            msgs = chat_service.chat_load(aid)
            self.assertEqual(len(msgs), before + 1)
            request = msgs[-1]
            self.assertIn("[MINDMAP_FORK:%s:2:3:5]" % MARKET, request["text"])
            rid = mm_agent._REQUEST_RE.search(request["text"]).group(1)
            ops = (self.branch(hexid(1), "大客户") + self.branch(hexid(2), "中小客户") + self.branch(hexid(3), "海外经销")
                   + self.branch(hexid(4), "央企集采", parent=hexid(1)) + self.branch(hexid(5), "电商平台", parent=hexid(2)))
            reply = {"request_id": rid, "base_revision": store.mindmap_load()["revision"],
                     "summary": "按客户类型拆成三类，并各补一个代表方向", "operations": ops}
            chat_service.chat_append(aid, aid, json.dumps(reply, ensure_ascii=False))
            page.wait_for_selector(".mm-fork-check", timeout=15000)
            self.assertEqual(page.locator(".mm-fork-check").count(), 5)
            self.assertEqual(page.locator(".mm-fork-depth-2").count(), 2)
            # 取消上级会连带取消下级
            page.locator('.mm-fork-check[data-id="%s"]' % hexid(1)).uncheck()
            self.assertFalse(page.locator('.mm-fork-check[data-id="%s"]' % hexid(4)).is_checked())
            page.locator('.mm-fork-check[data-id="%s"]' % hexid(4)).check()
            self.assertTrue(page.locator('.mm-fork-check[data-id="%s"]' % hexid(1)).is_checked())
            page.once("dialog", lambda d: d.accept())
            page.locator(".mm-result-card .mm-btn.mm-primary:has-text('应用勾选的分支')").click()
            page.wait_for_function("document.querySelectorAll('.mm-node').length === 9", timeout=8000)
            page.click("#mmFit")
            page.wait_for_timeout(200)
            saved = store.mindmap_load()
            self.assertEqual(len(saved["nodes"]), 9)
            for i, a in enumerate(saved["nodes"]):
                for b in saved["nodes"][i + 1:]:
                    self.assertFalse(overlaps(a, b), (a, b))
            self.assertTrue(page.locator("#mmUndo").is_visible())
            page.locator(".mm-board").scroll_into_view_if_needed()
            self.shot(page, "mm_fork_3_applied_desktop.png")
            page.once("dialog", lambda d: d.accept())
            page.click("#mmUndo")
            page.wait_for_function("document.querySelectorAll('.mm-node').length === 4", timeout=8000)
            self.assertEqual(len(store.mindmap_load()["nodes"]), 4)
            browser.close()

    def test_desktop_three_layer_fork_with_dropped_ops(self):
        from wbcore import chat as chat_service
        self.seed()
        aid = self.a1
        with sync_playwright() as p:
            browser, page = self.open_page(p, viewport={"width": 1280, "height": 900})
            page.click("#mmFit")
            page.locator('.mm-node[data-id="%s"]' % MARKET).click(button="right")
            page.locator('#mmCtxMenu [data-act="fork"]').click()
            page.wait_for_selector("#mmForkMask.open", timeout=3000)
            page.wait_for_timeout(500)
            options = page.locator("#mmForkCount option").evaluate_all("els => els.map(e => e.value)")
            self.assertEqual(options[-1], "20-20")
            self.assertIn("15-20", options)
            self.assertEqual(page.locator("#mmForkCount").input_value(), "3-5", "默认仍是 3–5")
            self.assertTrue(page.locator('input[name="mmForkDepth"][value="1"]').is_checked(), "默认 1 层")
            self.assertEqual(page.locator('input[name="mmForkDepth"]').count(), 3)
            page.fill("#mmForkDir", "按客户类型拆，再细到区域和打法")
            page.locator('input[name="mmForkDepth"][value="3"]').check()
            page.click("#mmForkPreviewBtn")
            page.wait_for_selector("#mmForkPreview .mm-preview-card", timeout=8000)
            prompt = page.locator("#mmForkPreview .mm-prompt").first.text_content()
            self.assertIn("[MINDMAP_FORK:%s:3:3:5]" % MARKET, prompt)
            self.assertIn("最多分 3 层", prompt)
            self.shot(page, "mm2_1_fork_dialog_3layers.png")
            page.click("#mmForkSendBtn")
            page.wait_for_selector("#mmForkMask:not(.open)", state="attached", timeout=5000)
            page.wait_for_selector(".mm-result-card h3:has-text('分叉：市场拓展')", timeout=5000)
            request = chat_service.chat_load(aid)[-1]
            rid = mm_agent._REQUEST_RE.search(request["text"]).group(1)
            h = hexid
            ops = (self.branch(h(1), "大客户") + self.branch(h(2), "中小客户") + self.branch(h(3), "海外经销")
                   + self.branch(h(11), "央企集采", parent=h(1)) + self.branch(h(12), "民营龙头", parent=h(1))
                   + self.branch(h(21), "电商平台", parent=h(2)) + self.branch(h(31), "东南亚", parent=h(3))
                   + self.branch(h(111), "年度框架协议", parent=h(11)) + self.branch(h(112), "招投标跟进", parent=h(11))
                   + self.branch(h(211), "旗舰店运营", parent=h(21))
                   + [{"op": "delete_node", "id": CHANNEL},
                      {"op": "update_node", "id": ROOT, "changes": {"text": "被篡改"}},
                      {"op": "add_edge", "from": h(2), "to": PRODUCT}]
                   + self.branch(h(1111), "第四层", parent=h(111)))
            reply = {"request_id": rid, "base_revision": store.mindmap_load()["revision"],
                     "summary": "按客户类型拆成三类，往下细到区域和具体打法", "operations": ops}
            chat_service.chat_append(aid, aid, json.dumps(reply, ensure_ascii=False))
            page.wait_for_selector(".mm-fork-check", timeout=15000)
            self.assertEqual(page.locator(".mm-fork-check").count(), 10)
            self.assertEqual(page.locator(".mm-fork-depth-3").count(), 3)
            notice = page.locator(".mm-fork-dropped").inner_text()
            self.assertIn("已忽略 5 条越界操作", notice)
            self.assertIn("不允许「删除节点」", notice)
            self.assertIn("超过所选的 3 层", notice)
            self.assertLessEqual(page.locator(".mm-fork-dropped li").count(), 5)
            # 三层连带：取消第一层 → 第二、三层一并取消；勾第三层 → 上级全部勾回
            page.locator('.mm-fork-check[data-id="%s"]' % h(1)).uncheck()
            for nid in (h(11), h(12), h(111), h(112)):
                self.assertFalse(page.locator('.mm-fork-check[data-id="%s"]' % nid).is_checked())
            page.locator('.mm-fork-check[data-id="%s"]' % h(112)).check()
            for nid in (h(1), h(11)):
                self.assertTrue(page.locator('.mm-fork-check[data-id="%s"]' % nid).is_checked())
            page.locator('.mm-fork-check[data-id="%s"]' % h(111)).check()
            page.locator('.mm-fork-check[data-id="%s"]' % h(12)).check()
            card = page.locator(".mm-result-card").last
            card.scroll_into_view_if_needed()
            if self.shots:
                os.makedirs(self.shots, exist_ok=True)
                card.screenshot(path=os.path.join(self.shots, "mm2_2_fork_preview_tree_3layers.png"))
            page.once("dialog", lambda d: d.accept())
            card.locator(".mm-btn.mm-primary:has-text('应用勾选的分支')").click()
            page.wait_for_function("document.querySelectorAll('.mm-node').length === 14", timeout=8000)
            saved = store.mindmap_load()
            self.assertEqual(len(saved["nodes"]), 14)
            texts = {n["text"] for n in saved["nodes"]}
            self.assertIn("线上渠道", texts, "越界的删除没有生效")
            self.assertIn("年度计划", texts, "越界的修改没有生效")
            self.assertNotIn("第四层", texts)
            self.assertNotIn({"from": h(2), "to": PRODUCT}, saved["edges"])
            for i, a in enumerate(saved["nodes"]):
                for b in saved["nodes"][i + 1:]:
                    self.assertFalse(overlaps(a, b), (a, b))
            page.click("#mmFit")
            page.wait_for_timeout(300)
            board = page.locator(".mm-board")
            board.scroll_into_view_if_needed()
            if self.shots:
                board.screenshot(path=os.path.join(self.shots, "mm2_3_applied_map_3layers.png"))
            browser.close()

    def test_mobile_long_press_opens_menu_and_bottom_sheet_dialog(self):
        self.seed()
        with sync_playwright() as p:
            browser, page = self.open_page(p, viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
            page.click("#mmFit")
            node = page.locator('.mm-node[data-id="%s"]' % MARKET)
            node.scroll_into_view_if_needed()
            b = node.bounding_box()
            x, y = b["x"] + b["width"] / 2, b["y"] + b["height"] / 2
            cdp = page.context.new_cdp_session(page)

            def press(hold_ms):
                cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
                page.wait_for_timeout(hold_ms)
                opened = page.evaluate("!document.getElementById('mmCtxMenu').hidden")
                cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                page.wait_for_timeout(120)
                return opened

            self.assertFalse(press(250), "短按不弹菜单")
            self.assertFalse(page.evaluate("!document.getElementById('mmCtxMenu').hidden"))
            self.assertTrue(press(700), "长按约 500ms 弹出菜单")
            self.assertTrue(page.evaluate("!document.getElementById('mmCtxMenu').hidden"), "松手后菜单仍在")
            menu = page.locator("#mmCtxMenu")
            self.assertIn("让 Agent 分叉", menu.inner_text())
            mb = menu.bounding_box()
            self.assertTrue(mb["x"] >= 0 and mb["x"] + mb["width"] <= 390)
            self.shot(page, "mm_fork_4_longpress_menu_mobile.png")
            self.assertEqual(store.mindmap_load()["nodes"][1], {"id": MARKET, "text": "市场拓展", "x": 900, "y": 400, "color": "blue"},
                             "长按不应拖动节点")
            page.locator('#mmCtxMenu [data-act="fork"]').tap()
            page.wait_for_selector("#mmForkMask.open", timeout=3000)
            page.wait_for_timeout(500)
            fb = page.locator("#mmForkBox").bounding_box()
            self.assertTrue(fb["x"] >= 0 and fb["x"] + fb["width"] <= 390.5 and fb["y"] + fb["height"] <= 844.5, fb)
            self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"))
            self.shot(page, "mm_fork_5_dialog_mobile.png")
            page.click("#mmForkPreviewBtn")
            page.wait_for_selector("#mmForkPreview .mm-preview-card", timeout=8000)
            self.assertFalse(page.locator("#mmForkSendBtn").is_disabled())
            page.click("#mmForkClose")
            page.wait_for_selector("#mmForkMask:not(.open)", state="attached", timeout=3000)
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
