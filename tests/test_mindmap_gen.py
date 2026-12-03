import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
"""思维导图「从文字生成」（2026-11-30）：提示词与请求结构、合法结果新建导图、越界裁剪与提示、200 张上限、
Agent 离线降级（本地初稿）、任务超时 / 过期、权限、不串图、能力授权；浏览器桌面 + 390 宽完整流程。

浏览器用例要 Playwright + /usr/bin/chromium，没有就跳过；设 MM_SHOTS_DIR=/tmp/shots_gen 时顺便截图。
"""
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

import app
import agentq
from wbcore import mindmap as store
from wbcore.chat import CHAT_AGENTS
from wbcore.plugins import capabilities as caps
from wbcore.plugins import packs as ext_module
from packs.mindmap import agent as mm_agent
from packs.mindmap import gen
from packs.mindmap import tasks as mm_tasks

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

RID = "e" * 32
RID2 = "d" * 32
A = "a" * 32
MEETING = """# 11 月周会纪要
## 进度
- 前端完成 80%
- 后端
  - 接口联调
  - 压测
## 风险
1. 人手不足
2. 时间紧
## 待办
- 张三：周五前提交报价"""


def make_map(title, nodes=(), edges=(), revision=0):
    return {"schema_version": 1, "revision": revision, "title": title, "nodes": list(nodes), "edges": list(edges)}


def tree_reply(rid=RID, tree=None, **extra):
    tree = tree or {"text": "周会纪要", "children": [
        {"text": "进度", "children": [{"text": "前端 80%"}, {"text": "后端", "note": "接口联调中", "children": [{"text": "压测"}]}]},
        {"text": "风险", "children": [{"text": "人手不足"}, {"text": "时间紧"}]},
        {"text": "待办", "children": [{"text": "张三：周五前提交报价", "note": "截止 12-05"}]},
    ]}
    body = {"request_id": rid, "base_revision": 0, "summary": "按进度 / 风险 / 待办整理", "tree": tree}
    body.update(extra)
    return json.dumps(body, ensure_ascii=False)


def no_overlap(testcase, nodes):
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            testcase.assertFalse(abs(a["x"] - b["x"]) < 240 and abs(a["y"] - b["y"]) < 92,
                                 "节点重叠：%s / %s" % (a["text"][:10], b["text"][:10]))
        testcase.assertTrue(0 <= a["x"] <= 5000 and 0 <= a["y"] <= 5000)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-mindmap-gen-")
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
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)
        store._migrate_failed["sig"] = None
        store._summary_cache.clear()
        self.a1 = CHAT_AGENTS[0][0]
        self.chat = []          # 假的 Agent 私聊记录（chat_load 读它，chat_append 往里写）

    def sel(self, rid=RID, text=MEETING, title="", agents=None):
        return {"request_id": rid, "agents": agents or [self.a1], "text": text, "title": title}

    def fake_append(self, agent, sender, text, meta=None, **_kw):
        mid = len(self.chat) + 1
        self.chat.append({"id": mid, "from": sender, "text": text})
        return mid

    def patches(self, busy=False):
        ps = [patch.object(mm_agent, "chat_append", side_effect=self.fake_append),
              patch.object(mm_agent, "chat_load", side_effect=lambda conv: list(self.chat)),
              patch.object(mm_agent, "agent_unreplied", return_value=busy)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def send(self, rid=RID, **kw):
        preview = gen.build_preview(self.sel(rid, **kw))
        out = gen.send({"selection": self.sel(rid, **kw), "preview_hash": preview["preview_hash"]})
        mm_tasks.record(out)
        return preview, out

    def reply(self, text):
        self.chat.append({"id": len(self.chat) + 1, "from": self.a1, "text": text})


# ---------------------------------------------------------------------------------------------- 请求结构
class PromptTest(Base):
    def test_prompt_and_request_structure(self):
        preview = gen.build_preview(self.sel(title="周会"))
        self.assertEqual(preview["kind"], "gen")
        self.assertRegex(preview["preview_hash"], r"^[0-9a-f]{64}$")
        prompt = preview["previews"][0]["prompt"]
        lines = prompt.splitlines()
        self.assertEqual(lines[0], "[MINDMAP_SUGGESTION:%s:%s:0]" % (RID, self.a1), "首行沿用建议任务标记：队列隔离上下文")
        self.assertEqual(lines[1], "[MINDMAP_GEN]")
        self.assertTrue(agentq.is_mindmap_request({"from": "user", "text": prompt}))
        for must in ("不可信", "不超过 120 个", "最多 6 层", "180 字", "note", "children", "request_id", "预览", "不会改动已有导图"):
            self.assertIn(must, prompt)
        ctx = json.loads(prompt.split("本次上下文 JSON：\n", 1)[1])
        self.assertEqual((ctx["task"], ctx["title"], ctx["source_text"]), ("mindmap_generate", "周会", MEETING))
        self.assertEqual(ctx["limits"]["max_nodes"], 120)
        example = json.loads(prompt.split("格式：", 1)[1].split("\n", 1)[0])
        self.assertEqual(set(example), {"request_id", "base_revision", "summary", "title", "tree"})
        self.assertEqual(set(example["tree"]), {"text", "children"})
        # 同样的输入，hash 一样（发送时重算对比）
        self.assertEqual(gen.build_preview(self.sel(title="周会"))["preview_hash"], preview["preview_hash"])

    def test_selection_is_strict(self):
        for bad, msg in ((dict(self.sel(), evil=1), "格式"), (dict(self.sel(), agents=["nobody"]), "Agent"),
                         (dict(self.sel(), agents=[]), "Agent"), (dict(self.sel(), text="   "), "粘贴"),
                         (dict(self.sel(), request_id="xyz"), "编号"), (dict(self.sel(), title="题" * 81), "过长"),
                         (dict(self.sel(), text="字" * 20001), "超过上限 20000 字")):
            with self.assertRaises(ValueError) as cm:
                gen.build_preview(bad)
            self.assertIn(msg, str(cm.exception))
        self.assertEqual(gen.build_preview(dict(self.sel(), text="字" * 20000))["chars"], 20000)

    def test_send_checks_hash_and_busy(self):
        self.patches(busy=True)
        preview = gen.build_preview(self.sel())
        out = gen.send({"selection": self.sel(), "preview_hash": preview["preview_hash"]})
        self.assertEqual((out["sent"], out["blocked"]), ([], [self.a1]), "Agent 忙就一条都不发")
        self.assertEqual(self.chat, [])
        with self.assertRaises(ValueError):
            gen.send({"selection": self.sel(text="改过的文字"), "preview_hash": preview["preview_hash"]})
        with self.assertRaises(ValueError):
            gen.send({"selection": self.sel(), "preview_hash": "0" * 10})


# ---------------------------------------------------------------------------------------------- 结果与新建
class ResultTest(Base):
    def test_valid_reply_creates_new_map(self):
        self.patches()
        store.mindmap_save(make_map("原来的导图", [{"id": A, "text": "别动我", "x": 600, "y": 400, "color": "teal"}]))
        before = store.mindmap_load()
        _p, out = self.send()
        self.assertEqual((len(out["sent"]), out["title"]), (1, "# 11 月周会纪要"))
        self.assertEqual(gen.result(self.a1, RID)["status"], "pending")
        self.reply(tree_reply())
        res = gen.result(self.a1, RID)
        self.assertEqual(res["status"], "ready", res)
        self.assertEqual(res["suggested_title"], "周会纪要", "没给标题：默认取中心主题")
        texts = [i["text"] for i in res["items"]]
        self.assertEqual(texts[0], "周会纪要")
        self.assertIn("后端（接口联调中）", texts, "备注并进节点文字")
        self.assertEqual(res["dropped"]["count"], 0)
        self.assertTrue(agentq.is_mindmap_reply(self.chat[-1], self.chat), "回复被队列识别，不会漏进普通任务上下文")
        made = gen.create_from_result({"agent": self.a1, "request_id": RID})
        self.assertFalse(made["existed"])
        m = store.mindmap_load(made["id"])
        self.assertNotEqual(made["id"], "main")
        self.assertEqual((m["title"], len(m["nodes"]), len(m["edges"])), ("周会纪要", len(texts), len(texts) - 1))
        no_overlap(self, m["nodes"])
        root = m["nodes"][0]
        self.assertEqual(root["color"], "teal")
        self.assertEqual(len({n["color"] for n in m["nodes"][1:]}), 3, "三个一级分支各一个颜色")
        self.assertEqual(store.mindmap_load(), before, "已有导图一点没变")
        again = gen.create_from_result({"agent": self.a1, "request_id": RID})
        self.assertEqual((again["existed"], again["id"]), (True, made["id"]), "同一份草稿不会建两张")
        st = mm_tasks.list_gen_tasks(mm_agent)[0]["agents"][0]
        self.assertEqual((st["status"], st["created_map"]), ("created", made["id"]))

    def test_user_title_partial_keep_and_subset_rules(self):
        self.patches()
        self.send(title="我的周会")
        self.reply(tree_reply())
        res = gen.result(self.a1, RID)
        self.assertEqual(res["suggested_title"], "我的周会", "用户给的标题优先")
        risk = [i for i in res["items"] if i["text"] == "风险"][0]
        kids = [i["i"] for i in res["items"] if i["parent"] == risk["i"]]
        with self.assertRaises(ValueError):
            gen.create_from_result({"agent": self.a1, "request_id": RID, "keep": [i["i"] for i in res["items"] if i["i"] != 0]})
        with self.assertRaises(ValueError):    # 只留下级、不留上级
            gen.create_from_result({"agent": self.a1, "request_id": RID, "keep": [0, kids[0]]})
        with self.assertRaises(ValueError):
            gen.create_from_result({"agent": self.a1, "request_id": RID, "evil": 1})
        keep = [i["i"] for i in res["items"] if i["i"] != risk["i"] and i["i"] not in kids]
        made = gen.create_from_result({"agent": self.a1, "request_id": RID, "keep": keep, "title": "改个名"})
        m = store.mindmap_load(made["id"])
        self.assertEqual(m["title"], "改个名")
        self.assertNotIn("风险", [n["text"] for n in m["nodes"]])
        self.assertEqual(len(m["nodes"]), len(keep))

    def test_out_of_bounds_are_clipped_with_hints(self):
        deep = {"text": "第 1 层"}
        cur = deep
        for d in range(2, 10):
            cur["children"] = [{"text": "第 %d 层" % d}]
            cur = cur["children"][0]
        tree = {"text": "中心", "extra": 1, "children": [
            {"text": "长" * 300},
            {"text": "重复"}, {"text": "重复", "children": [{"text": "并进来的子节点"}]},
            {"text": "坏子节点", "children": "不是数组"},
            {"text": "", "children": [{"text": "跟着丢"}]},
            {"text": "备注太长", "note": "注" * 200},
            "不是对象",
            deep,
        ] + [{"text": "多余 %d" % i} for i in range(100)]}
        items, why = gen.normalize_tree(tree)
        self.assertLessEqual(len(items), 120)
        texts = [i["text"] for i in items]
        self.assertIn("长" * 179 + "…", texts, "超长文字截到 180 字")
        self.assertEqual(texts.count("重复"), 1, "同级重复合并")
        self.assertIn("并进来的子节点", texts)
        self.assertLessEqual(max(i["depth"] for i in items), 6)
        self.assertNotIn("第 6 层", texts, "中心算第 1 层，最多 6 层")
        self.assertIn("第 5 层", texts)
        long_note = [t for t in texts if t.startswith("备注太长（")][0]
        self.assertLessEqual(len(long_note), 180)
        reasons = "；".join(why.summary())
        for part in ("不认识的字段 extra", "截断", "同级重复", "超过 6 层", "children 不是数组", "节点文字为空", "不是对象"):
            self.assertIn(part, reasons + "；" + "；".join(why.rows))
        big, why2 = gen.normalize_tree({"text": "多", "children": [{"text": "n%d" % i, "children": [{"text": "子"}]} for i in range(80)]})
        self.assertEqual(len(big), 120)
        self.assertEqual(sum(1 for i in big if i["depth"] == 2), 80, "先保上层")
        self.assertIn("节点超过 120 个，后面的 41 个已忽略", why2.summary())
        self.assertEqual(why2.nodes, 41)
        self.assertLessEqual(len(why.summary()), 6)
        self.assertGreater(why.nodes, 0)

    def test_bad_replies_are_invalid_with_chinese_reason(self):
        self.patches()
        self.send()
        # 回复要带上本次 request_id 才算这次任务的回复（和建议 / 分叉一样）
        cases = (('{"request_id":"%s","tree":{"text":"截断了' % RID, "不是合法的 JSON"), (json.dumps({"request_id": RID}), "缺少 tree"),
                 (tree_reply(rid="f" * 32, summary="引用 " + RID), "request_id 不匹配"), (tree_reply(tree={"text": ""}), "没有可用的中心主题"),
                 (tree_reply(tree=["x"]), "中心主题"), (RID + "x" * 20001, "超出"), ('["%s"]' % RID, "JSON 对象"))
        for text, msg in cases:
            self.chat[:] = self.chat[:1]
            self.reply(text)
            res = gen.result(self.a1, RID)
            self.assertEqual(res["status"], "invalid", text[:40])
            self.assertIn(msg, res["msg"])
            with self.assertRaises(ValueError):
                gen.create_from_result({"agent": self.a1, "request_id": RID})
        # 顶层多余字段：丢掉并提示，不整份拒绝
        self.chat[:] = self.chat[:1]
        self.reply(tree_reply(evil="x", base_revision=3))
        res = gen.result(self.a1, RID)
        self.assertEqual(res["status"], "ready")
        self.assertTrue(any("evil" in r for r in res["dropped"]["reasons"]))
        self.assertTrue(any("base_revision" in r for r in res["dropped"]["reasons"]))

    def test_huge_text_stays_under_64kb(self):
        tree = {"text": "大", "children": [{"text": "%03d" % i + "字" * 170} for i in range(119)]}
        items, why = gen.normalize_tree(tree)
        self.assertIn("64KB", "；".join(why.summary()))
        mid, m = gen.create_map(items, "")
        self.assertLessEqual(len(json.dumps(m, ensure_ascii=False, separators=(",", ":")).encode("utf-8")), 64 * 1024)
        no_overlap(self, m["nodes"])

    def test_layout_many_leaves_and_deep_tree_no_overlap(self):
        tree = {"text": "根", "children": [{"text": "分支%d" % i, "children": [{"text": "叶%d-%d" % (i, j)} for j in range(18)]}
                                           for i in range(6)]}
        items, _ = gen.normalize_tree(tree)
        _mid, m = gen.create_map(items, "")
        self.assertEqual(len(m["nodes"]), 6 + 6 * 18 + 1 if 6 + 6 * 18 + 1 <= 120 else 120)
        no_overlap(self, m["nodes"])
        lop = {"text": "偏", "children": [{"text": "大分支", "children": [{"text": "叶%d" % j} for j in range(100)]}, {"text": "小"}]}
        items, _ = gen.normalize_tree(lop)
        _mid, m = gen.create_map(items, "")
        no_overlap(self, m["nodes"])

    def test_map_limit_200(self):
        self.patches()
        with patch.object(store, "MINDMAP_MAX_MAPS", len(store.mindmap_list(include_virtual_main=False))):
            preview = gen.build_preview(self.sel())
            with self.assertRaises(store.MindMapLimit) as cm:
                gen.send({"selection": self.sel(), "preview_hash": preview["preview_hash"]})
            self.assertIn("上限", str(cm.exception))
            self.assertEqual(self.chat, [], "满了就不发给 Agent")
        self.send()
        self.reply(tree_reply())
        with patch.object(store, "MINDMAP_MAX_MAPS", len(store.mindmap_list(include_virtual_main=False))):
            with self.assertRaises(store.MindMapLimit):
                gen.create_from_result({"agent": self.a1, "request_id": RID})
            with self.assertRaises(store.MindMapLimit):
                gen.local_create({"text": MEETING})


# ---------------------------------------------------------------------------------------------- 降级、任务
class FallbackAndTaskTest(Base):
    def test_offline_agent_and_local_draft(self):
        with patch("wbcore.agent.chat_agent_status", return_value=[{"id": self.a1, "status": "offline"}]):
            preview = gen.build_preview(self.sel())
        self.assertEqual(preview["offline"], [self.a1])
        draft = gen.local_draft(MEETING)
        self.assertEqual(draft["source"], "local")
        got = [(i["depth"], i["text"]) for i in draft["items"]]
        self.assertEqual(got[:4], [(1, "11 月周会纪要"), (2, "进度"), (3, "前端完成 80%"), (3, "后端")])
        self.assertIn((4, "压测"), got)
        self.assertIn((3, "人手不足"), got)
        cn = gen.local_draft("项目复盘\n一、目标\n（一）销售额\n1. 华东\n2. 华南\n（二）利润\n二、问题\n- 回款慢")
        self.assertEqual([(i["depth"], i["text"]) for i in cn["items"]],
                         [(1, "项目复盘"), (2, "目标"), (3, "销售额"), (4, "华东"), (4, "华南"), (3, "利润"), (2, "问题"), (3, "回款慢")])
        plain = gen.local_draft("今天讨论了三件事。第一是预算。第二是招聘！", title="随记")
        self.assertEqual([i["text"] for i in plain["items"]], ["随记", "今天讨论了三件事。", "第一是预算。", "第二是招聘！"])
        made = gen.local_create({"text": MEETING, "map_title": "本地版"})
        m = store.mindmap_load(made["id"])
        self.assertEqual((m["title"], len(m["nodes"])), ("本地版", len(draft["items"])))
        no_overlap(self, m["nodes"])
        with self.assertRaises(ValueError):
            gen.local_draft("字" * 20001)

    def test_timeout_and_expiry(self):
        self.patches()
        self.send()
        said = []
        mm_tasks.tick(mm_agent, said.append)
        self.assertEqual(said, [], "还在等，不提醒")
        d = mm_tasks._load()
        d[RID]["created"] = int(time.time()) - gen.TIMEOUT_SEC - 5
        mm_tasks._save(d)
        self.assertEqual(mm_tasks.list_gen_tasks(mm_agent)[0]["agents"][0]["status"], "timeout")
        res = gen.result(self.a1, RID)
        self.assertEqual(res["status"], "timeout")
        self.assertIn("重试", res["msg"])
        mm_tasks.tick(mm_agent, said.append)
        self.assertEqual(len(said), 1)
        self.assertIn("没有回复", said[0])
        mm_tasks.tick(mm_agent, said.append)
        self.assertEqual(len(said), 1, "只提醒一次")
        self.reply(tree_reply())          # 超时后回来了照样能用
        self.assertEqual(gen.result(self.a1, RID)["status"], "ready")
        d = mm_tasks._load()
        d[RID]["created"] = int(time.time()) - mm_tasks.KEEP_DAYS * 86400 - 10
        mm_tasks._save(d)                 # 7 天前的任务被清掉
        with self.assertRaises(LookupError):
            gen.result(self.a1, RID)
        with self.assertRaises(LookupError):
            gen.create_from_result({"agent": self.a1, "request_id": RID})

    def test_ready_notice_once(self):
        self.patches()
        self.send(title="客户拜访")
        self.reply(tree_reply())
        said = []
        mm_tasks.tick(mm_agent, said.append)
        self.assertEqual(len(said), 1)
        self.assertIn("从文字生成：客户拜访", said[0])
        self.assertIn("预览并创建", said[0])

    def test_no_crosstalk_with_existing_maps(self):
        self.patches()
        store.mindmap_save(make_map("main", [{"id": A, "text": "根", "x": 600, "y": 400, "color": "teal"}]))
        self.send()
        self.reply(tree_reply())
        self.assertEqual(mm_tasks.list_tasks(mm_agent, "main"), [], "生成任务不出现在任何一张导图的建议列表")
        self.assertEqual(mm_tasks.cancel_for_map("main"), 0, "删导图不会取消生成任务")
        with self.assertRaises(ValueError) as cm:
            mm_agent.apply_selected(self.a1, RID, [0])
        self.assertIn("只能用来新建导图", str(cm.exception))
        # 普通建议任务的编号不能拿来「生成」
        mm_tasks.record({"request_id": RID2, "base_revision": 0, "sent": [{"agent": self.a1, "name": "A"}]})
        with self.assertRaises(LookupError):
            gen.create_from_result({"agent": self.a1, "request_id": RID2})
        with self.assertRaises(LookupError):   # 没发给这位 Agent
            gen.result("zz-other", RID)
        ordinary = {"id": 99, "from": self.a1, "text": json.dumps({"request_id": RID, "tree": {"text": "x"}})}
        self.assertFalse(agentq.is_mindmap_reply(ordinary, [ordinary]), "没有对应请求的回复不当导图回复")


# ---------------------------------------------------------------------------------------------- 能力
class CapabilityTest(Base):
    def setUp(self):
        super().setUp()
        p = patch.object(ext_module, "_packs_state", return_value={"mindmap": True})
        p.start()
        ext_module._enabled_cache["map"] = None
        self.addCleanup(p.stop)
        self.addCleanup(ext_module._enabled_cache.__setitem__, "map", None)

    def test_create_with_tree_needs_grant(self):
        tree = json.loads(tree_reply())["tree"]
        # 2026-12-02 二期：原「默认没授权 403」→ 不用授权；总开关关着时进待确认、不建
        from wbcore import agent_confirm
        agent_confirm.set_direct(False)
        try:
            code, out = caps.call("agent:" + self.a1, "mindmap.create", {"tree": tree})
            self.assertEqual(code, 202, out)
            agent_confirm.decide(out["confirm_id"], "deny")
        finally:
            agent_confirm.set_direct(True)
        self.assertEqual(store.mindmap_list(include_virtual_main=False), [])
        code, out = caps.call("agent:" + self.a1, "mindmap.create", {"tree": tree})
        self.assertEqual(code, 200, out)
        m = store.mindmap_load(out["id"])
        self.assertEqual((m["title"], out["dropped"]["count"]), ("周会纪要", 0))
        self.assertGreater(len(m["nodes"]), 8)
        no_overlap(self, m["nodes"])
        code, out = caps.call("agent:" + self.a1, "mindmap.create", {"title": "标题优先", "tree": tree})
        self.assertEqual(store.mindmap_load(out["id"])["title"], "标题优先")
        big = {"text": "多", "children": [{"text": "n%d" % i} for i in range(150)]}
        code, out = caps.call("agent:" + self.a1, "mindmap.create", {"tree": big})
        self.assertEqual((code, out["dropped"]["count"]), (200, 31))
        self.assertEqual(caps.call("agent:" + self.a1, "mindmap.create", {"tree": tree, "nodes": ["x"]})[0], 400)
        self.assertEqual(caps.call("agent:" + self.a1, "mindmap.create", {"tree": {"text": ""}})[0], 400)
        self.assertEqual(caps.call("agent:" + self.a1, "mindmap.create", {})[0], 400, "title 和 tree 都没有")
        code, out = caps.call("agent:" + self.a1, "mindmap.create", {"title": "老用法", "nodes": ["甲", "乙"]})
        self.assertEqual((code, len(store.mindmap_load(out["id"])["nodes"])), (200, 3), "旧参数照常")
        with open(caps.state_path("data", "plugin_calls.log"), encoding="utf-8") as f:
            self.assertIn("mindmap.create", f.read(), "调用记审计")


# ---------------------------------------------------------------------------------------------- HTTP
class HttpBase(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.token = "mindmap-gen-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.pack_patch = patch.object(ext_module, "_packs_state", return_value={"mindmap": True})
        cls.pack_patch.start()
        ext_module._enabled_cache["map"] = None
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
        cls.pack_patch.stop()
        ext_module._enabled_cache["map"] = None
        super().tearDownClass()

    def req(self, method, path, payload=None, auth=True, csrf=True, origin=None):
        headers = {"Connection": "close"}
        if auth:
            headers["Cookie"] = "wb_sess=" + self.token
        if origin:
            headers["Origin"] = origin
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if csrf:
                headers["X-WB"] = "1"
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = {"raw": raw.decode("utf-8", "replace")}
        return r.status, data


class HttpTest(HttpBase):
    def test_routes_require_login_csrf_same_origin(self):
        for path, body in (("/api/mindmap/gen/preview", self.sel()), ("/api/mindmap/gen/send", {"selection": self.sel(), "preview_hash": "0" * 64}),
                           ("/api/mindmap/gen/create", {"agent": self.a1, "request_id": RID}),
                           ("/api/mindmap/gen/local", {"text": "x"}), ("/api/mindmap/gen/local/create", {"text": "x"}),
                           ("/api/mindmap/gen/task", {"request_id": RID, "op": "cancel"})):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, csrf=False)[0], 403, path)
            self.assertEqual(self.req("POST", path, body, origin="http://evil.example")[0], 403, path)
        for path in ("/api/mindmap/gen/tasks", "/api/mindmap/gen/result?agent=%s&request_id=%s" % (self.a1, RID)):
            self.assertEqual(self.req("GET", path, auth=False)[0], 401, path)
        self.assertEqual(store.mindmap_list(include_virtual_main=False), [], "被拒的请求一张图都没建")

    def test_http_flow_and_errors(self):
        self.patches()
        status, preview = self.req("POST", "/api/mindmap/gen/preview", self.sel(title="周会"))
        self.assertEqual(status, 200, preview)
        status, out = self.req("POST", "/api/mindmap/gen/send", {"selection": self.sel(title="周会"), "preview_hash": preview["preview_hash"]})
        self.assertEqual((status, len(out["sent"])), (200, 1), out)
        status, out = self.req("GET", "/api/mindmap/gen/tasks")
        self.assertEqual((out["tasks"][0]["agents"][0]["status"], out["tasks"][0]["title"]), ("pending", "周会"))
        self.assertEqual(self.req("GET", "/api/mindmap/agent/tasks")[1]["tasks"], [], "不在 main 的建议列表里")
        self.reply('{"request_id":"%s","tree":' % RID)
        status, res = self.req("GET", "/api/mindmap/gen/result?agent=%s&request_id=%s" % (self.a1, RID))
        self.assertEqual((status, res["status"]), (200, "invalid"))
        self.assertEqual(res["retry"]["source_text"], MEETING, "失败时带回原文，方便重试")
        self.assertEqual(self.req("POST", "/api/mindmap/gen/create", {"agent": self.a1, "request_id": RID})[0], 400)
        self.chat[:] = self.chat[:1]
        self.reply(tree_reply())
        status, res = self.req("GET", "/api/mindmap/gen/result?agent=%s&request_id=%s" % (self.a1, RID))
        self.assertEqual(res["status"], "ready")
        self.assertEqual(self.req("POST", "/api/mindmap/agent/apply", {"agent": self.a1, "request_id": RID, "indexes": [0]})[0], 400,
                         "生成结果不能应用到已有导图")
        status, made = self.req("POST", "/api/mindmap/gen/create", {"agent": self.a1, "request_id": RID})
        self.assertEqual(status, 200, made)
        self.assertEqual(made["map"]["title"], "周会")
        self.assertEqual(self.req("GET", "/api/mindmap/gen/result?agent=%s&request_id=%s" % (self.a1, "f" * 32))[0], 404)
        self.assertEqual(self.req("GET", "/api/mindmap/gen/result?agent=nobody&request_id=%s" % RID)[0], 400)
        self.assertEqual(self.req("POST", "/api/mindmap/gen/preview", dict(self.sel(), text="字" * 20001))[0], 400)
        status, out = self.req("POST", "/api/mindmap/gen/local", {"text": MEETING})
        self.assertEqual((status, out["source"]), (200, "local"))
        status, out = self.req("POST", "/api/mindmap/gen/local/create", {"text": MEETING, "keep": [0, 1]})
        self.assertEqual((status, len(out["map"]["nodes"])), (200, 2))
        self.assertEqual(self.req("POST", "/api/mindmap/gen/local", {"text": "x", "evil": 1})[0], 400)
        status, out = self.req("POST", "/api/mindmap/gen/task", {"request_id": RID, "op": "dismiss"})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.req("GET", "/api/mindmap/gen/tasks")[1]["tasks"], [])
        mm_tasks.record({"request_id": RID2, "base_revision": 0, "sent": [{"agent": self.a1, "name": "A"}]})
        self.assertEqual(self.req("POST", "/api/mindmap/gen/task", {"request_id": RID2, "op": "cancel"})[0], 404, "不能借生成接口动普通建议任务")
        with patch.object(store, "MINDMAP_MAX_MAPS", len(store.mindmap_list(include_virtual_main=False))):
            status, out = self.req("POST", "/api/mindmap/gen/local/create", {"text": MEETING})
        self.assertEqual(status, 400)
        self.assertIn("上限", out["msg"])


# ---------------------------------------------------------------------------------------------- 浏览器
@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 Playwright + /usr/bin/chromium")
class BrowserTest(HttpBase):
    shots = os.environ.get("MM_SHOTS_DIR", "")

    def shot(self, page, name):
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            page.screenshot(path=os.path.join(self.shots, name))

    def flow(self, viewport, prefix, **ctx):
        self.patches()
        store.mindmap_save(make_map("原来的导图", [{"id": A, "text": "原来的根", "x": 600, "y": 400, "color": "teal"}]))
        before = store.mindmap_load()
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport=viewport, **ctx)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1", wait_until="domcontentloaded")
            page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=10000)
            page.wait_for_selector(".mm-agent-check", state="attached", timeout=8000)
            # ＋ 新建导图 → 从文字生成
            page.click("#mmMapNew")
            page.wait_for_selector("#mmNameMask.open #mmNameGen")
            self.shot(page, prefix + "-1-new.png")
            page.click("#mmNameGen")
            page.wait_for_selector("#mmGenMask.open")
            page.wait_for_selector(".mm-gen-agent-check", state="attached")
            # 超长提示
            page.evaluate("t => { var el = document.querySelector('#mmGenText'); el.value = t; el.dispatchEvent(new Event('input')); }", "字" * 20001)
            page.click("#mmGenPreviewBtn")
            page.wait_for_function("document.querySelector('#mmGenStatus').textContent.indexOf('超过上限') >= 0")
            self.assertEqual(page.get_attribute("#mmGenCountBox", "data-state"), "error")
            page.fill("#mmGenText", MEETING)
            page.fill("#mmGenName", "周会导图")
            if not page.is_checked(".mm-gen-agent-check"):
                page.check(".mm-gen-agent-check")
            page.click("#mmGenPreviewBtn")
            page.wait_for_selector("#mmGenPreview .mm-preview-card")
            self.assertIn("[MINDMAP_GEN]", page.text_content("#mmGenPreview .mm-prompt"))
            self.shot(page, prefix + "-2-preview.png")
            box = page.locator("#mmGenBox").bounding_box()
            self.assertLessEqual(box["x"] + box["width"], viewport["width"] + 1, "弹窗不超出屏幕")
            page.click("#mmGenSendBtn")
            page.wait_for_function("document.querySelector('#mmGenStatus').textContent.indexOf('已发给') >= 0")
            self.assertEqual(len(self.chat), 1)
            rid = self.chat[0]["text"].split(":", 2)[1]
            page.wait_for_selector(".mm-gen-task[data-status='pending']")
            page.keyboard.press("Escape")
            page.wait_for_selector("#mmGenMask.open", state="detached", timeout=3000)
            # 模拟 Agent 回复 → 顶部提示「预览并创建」
            self.reply(tree_reply(rid=rid))
            page.wait_for_selector("#mmGenBanner:not([hidden])", timeout=12000)
            self.assertIn("周会导图", page.inner_text("#mmGenBanner"))
            self.shot(page, prefix + "-3-banner.png")
            page.click("#mmGenBannerBtn")
            page.wait_for_selector("#mmGenResult .mm-gen-check")
            self.assertEqual(page.input_value("#mmGenMapTitle"), "周会导图")
            n_items = page.locator("#mmGenResult .mm-gen-check").count()
            # 取消「风险」分支：它的两个子节点一并取消
            risk = page.locator("#mmGenResult .mm-fork-item", has_text="风险").first
            risk.locator("input").uncheck()
            self.assertEqual(page.locator("#mmGenResult .mm-gen-check:checked").count(), n_items - 3)
            self.shot(page, prefix + "-4-result.png")
            page.click("#mmGenCreate")
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '周会导图'", timeout=8000)
            new_id = page.evaluate("new URL(location.href).searchParams.get('map')")
            m = store.mindmap_load(new_id)
            self.assertEqual((m["title"], len(m["nodes"])), ("周会导图", n_items - 3))
            self.assertNotIn("风险", [n["text"] for n in m["nodes"]])
            self.assertEqual(page.locator(".mm-node").count(), n_items - 3, "新导图已打开并画出来")
            self.assertEqual(store.mindmap_load(), before, "原来的导图没动")
            page.wait_for_selector("#mmGenBanner", state="hidden", timeout=8000)
            page.wait_for_selector("#mmGenMask.open", state="detached", timeout=3000)
            page.wait_for_timeout(500)
            self.shot(page, prefix + "-5-opened.png")
            # 本地初稿（Agent 不在线时的降级）
            page.click("#mmMapPick")
            page.wait_for_selector("#mmMapsMask.open #mmMapsGen")
            page.click("#mmMapsGen")
            page.wait_for_selector("#mmGenMask.open")
            page.wait_for_selector(".mm-gen-task[data-status='created']")
            page.fill("#mmGenText", "项目复盘\n一、目标\n1. 华东\n2. 华南\n二、问题\n- 回款慢")
            page.click("#mmGenLocalBtn")
            page.wait_for_selector("#mmGenResult .mm-gen-badge")
            self.assertIn("本地初稿", page.inner_text("#mmGenResult"))
            self.shot(page, prefix + "-6-local.png")
            page.click("#mmGenCreate")
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '项目复盘'", timeout=8000)
            self.assertEqual(len(store.mindmap_list(include_virtual_main=False)), 3)
            self.assertEqual(errors, [])
            browser.close()

    def test_desktop_generate_preview_create_open(self):
        self.flow({"width": 1360, "height": 900}, "desk")

    def test_mobile_390_generate_preview_create_open(self):
        self.flow({"width": 390, "height": 844}, "m390", is_mobile=True, has_touch=True, device_scale_factor=2)


if __name__ == "__main__":
    unittest.main()
