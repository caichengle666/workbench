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
"""全局搜索（2026-11-30）：GET /api/search、搜索提供者登记表（search.source.*）、能力 search.query、前端命令面板。

浏览器用例要 Playwright + /usr/bin/chromium，没有就跳过；设 SEARCH_SHOTS_DIR=/tmp/shots_search 时顺便截图。
"""
import http.client
import json
import os
import shutil
import threading
import time
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
from wbcore import chat, search, todos, work_records
from wbcore import mindmap as store
from wbcore.cncal import countdown_save
from wbcore.plugins import capabilities as caps
from wbcore.plugins import host as plugin_host
from wbcore.plugins import packs as ext
from packs.files import core as fcore
from packs.notes import core as ncore

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

STATE = _WB_TEST_STATE
A, B, C = "a" * 32, "b" * 32, "c" * 32
AG = chat.CHAT_AGENTS[0][0]
AG2 = chat.CHAT_AGENTS[1][0] if len(chat.CHAT_AGENTS) > 1 else AG
PACKS_ON = {"mindmap": True, "files": True, "notes": True}


def node(nid, text, x=600, y=400, color="teal"):
    return {"id": nid, "text": text, "x": x, "y": y, "color": color}


def make_map(title, nodes=(), revision=0):
    return {"schema_version": 1, "revision": revision, "title": title, "nodes": [dict(n) for n in nodes], "edges": []}


def reset_state():
    """清空搜索会碰到的全部运行数据（每个用例从干净的数据开始）。"""
    for rel in ("data/mindmaps", "data/files", "data/notes", "chat/history", "chat/seq"):
        shutil.rmtree(os.path.join(STATE, rel), ignore_errors=True)
    for rel in ("todos.json", "work_records.json", "data/countdowns.json", "countdowns.json", "chat/groups.json"):
        try:
            os.remove(os.path.join(STATE, rel))
        except OSError:
            pass
    store._summary_cache.clear()
    search._mm_cache.clear()
    search._chat_cache.clear()
    search._cal_cache.update(key=None, at=0.0, events=[])


def seed():
    """每种类型各放一条含「报价」的数据，外加干扰项。"""
    store.mindmap_save(make_map("年度计划 Alpha", [node(A, "Nova 报价 跟进节点"), node(B, "别的节点", 300, 200)]))
    other, _ = store.mindmap_create("读书笔记")
    store.mindmap_save(make_map("读书笔记", [node(C, "第一章 报价理论", 500, 300)]), other)
    t = todos.todo_save({"title": "跟进 Nova 报价", "due_date": "2026-12-05"})
    todos.todo_save({"title": "买菜"})
    w = work_records.work_records_save({"work_date": "2026-11-30", "customer_project": "华东客户", "category": "客户跟进",
                                        "content": "谈了 nova 报价，下周再确认", "next_step": "发合同"})
    m1 = chat.chat_append(AG, "user", "帮我查一下 Nova 的报价走势")
    chat.chat_append(AG, AG, "好的，我去看看")
    countdown_save({"hidden": [], "items": [{"name": "报价截止日", "date": "2026-12-20"}]})
    fcore.ensure_dirs()
    tmp = os.path.join(fcore.root(), "seed.tmp")
    with open(tmp, "w") as f:
        f.write("hi")
    fm = fcore._commit(tmp, "Nova报价单.xlsx", 2)
    note = ncore.save({"cat": "idea", "title": "灵感", "body": "**Nova** 的想法，回头整理成报价策略", "tags": ["市场"],
                       "date": "2026-11-29"})
    return {"todo": t["id"], "wr": w["id"] if isinstance(w, dict) and "id" in w else None, "msg": m1, "map2": other,
            "file": fm["id"], "note": note["id"]}


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pack_patch = patch.object(ext, "_packs_state", return_value=dict(PACKS_ON))
        cls.pack_patch.start()
        ext._enabled_cache["map"] = None

    @classmethod
    def tearDownClass(cls):
        cls.pack_patch.stop()
        ext._enabled_cache["map"] = None

    def setUp(self):
        reset_state()
        ext._enabled_cache["map"] = None

    def groups(self, out):
        return dict((g["type"], g) for g in out["groups"])


# ---------------------------------------------------------------------------------------------- 后端
class SearchCoreTest(Base):
    def test_each_type_hits(self):
        ids = seed()
        out = search.search("报价")
        g = self.groups(out)
        self.assertFalse(out["partial"])
        for t in ("mindmap", "todos", "calendar", "work_records", "chat", "files", "notes"):
            self.assertIn(t, g, "类型 %s 应有结果" % t)
            self.assertTrue(g[t]["items"])
        # 导图：节点命中带导图 id + 节点 id，两张导图都能搜到
        urls = [it["url"] for it in g["mindmap"]["items"]]
        self.assertIn("/?mode=mindmap&map=main&node=" + A, urls)
        self.assertIn("/?mode=mindmap&map=%s&node=%s" % (ids["map2"], C), urls)
        self.assertNotIn("/?mode=mindmap&map=main&node=" + B, urls, "节点文字不含关键词的不列")
        # 聊天：会话 + 消息号
        ch = g["chat"]["items"][0]
        self.assertEqual(ch["url"], "/?mode=agent&view=chat&a=%s&msg=%d" % (AG, ids["msg"]))
        self.assertEqual(ch["snippet"][ch["marks"][0][0]:ch["marks"][0][1]], "报价")
        # 待办 / 日程 / 工作记录 / 文件 / 随手记的跳转地址
        self.assertEqual(g["todos"]["items"][0]["url"], "/?mode=home&todo=%s&date=2026-12-05" % ids["todo"])
        self.assertEqual(g["todos"]["items"][0]["date"], "2026-12-05")
        self.assertEqual(g["calendar"]["items"][0]["url"], "/?mode=home&date=2026-12-20")
        self.assertTrue(g["work_records"]["items"][0]["url"].startswith("/?mode=notes&cat=work&id=wr-"))
        self.assertEqual(g["files"]["items"][0]["url"], "/?mode=files&id=" + ids["file"])
        self.assertEqual(g["notes"]["items"][0]["url"], "/?mode=notes&id=" + ids["note"])
        self.assertNotIn("**", g["notes"]["items"][0]["snippet"], "随手记摘要去掉 Markdown 记号")
        # 每条都有标题、时间或日期
        for grp in out["groups"]:
            for it in grp["items"]:
                self.assertTrue(it["title"])
                self.assertTrue(it["time"] or it.get("date"), it)
        # 结果按类型分组、顺序固定
        self.assertEqual([x["type"] for x in out["groups"]],
                         ["mindmap", "todos", "calendar", "work_records", "chat", "files", "notes"])

    def test_multiple_keywords_intersect(self):
        seed()
        g = self.groups(search.search("nova 报价"))
        self.assertEqual([it["title"] for it in g["todos"]["items"]], ["跟进 Nova 报价"])
        self.assertNotIn("calendar", g, "「报价截止日」没有 nova")
        g2 = self.groups(search.search("报价 走势"))
        self.assertEqual(list(g2), ["chat"])
        self.assertEqual(search.search("报价 不存在的词")["groups"], [])
        # 全角空格也算分隔
        self.assertIn("chat", self.groups(search.search("报价\u3000走势")))
        # 标出每个词的位置
        it = g["todos"]["items"][0]
        self.assertEqual([it["title"][a:b] for a, b in it["title_marks"]], ["Nova", "报价"])

    def test_case_insensitive(self):
        seed()
        for q in ("nova", "NOVA", "Nova", "ALPHA", "alpha"):
            out = search.search(q)
            self.assertTrue(out["groups"], q)
        g = self.groups(search.search("nOVA 报价"))
        self.assertIn("work_records", g)   # 原文是小写 nova
        self.assertIn("todos", g)          # 原文是首字母大写 Nova
        self.assertEqual(search.parse_words("  NOVA  nova Nova "), ["nova"])

    def test_type_filter(self):
        seed()
        out = search.search("报价", ["chat", "todos"])
        self.assertEqual(sorted(self.groups(out)), ["chat", "todos"])
        self.assertEqual(len(out["types"]), 7, "types 总是列出全部可用类型（给前端 chip）")
        self.assertEqual(search.search("报价", ["nope"])["groups"], [])
        self.assertEqual(search.parse_types("chat, todos,,BAD,chat"), ["chat", "todos"])

    def test_limit_and_more(self):
        for i in range(12):
            todos.todo_save({"title": "批量报价 %d" % i})
        out = search.search("批量报价", ["todos"], limit=5)
        g = self.groups(out)["todos"]
        self.assertEqual(len(g["items"]), 5)
        self.assertTrue(g["more"])
        g = self.groups(search.search("批量报价", ["todos"], limit=12))["todos"]
        self.assertEqual(len(g["items"]), 12)
        self.assertFalse(g["more"])

    def test_timeout_marks_partial_and_keeps_others(self):
        seed()
        gate = threading.Event()

        def slow(args, ctx):
            gate.wait(5)
            return {"items": []}
        search.register_source("zzslow", slow, "慢的", order=99)
        try:
            t0 = time.monotonic()
            out = search.search("报价", budget=0.4)
            took = time.monotonic() - t0
            self.assertLess(took, 1.2, "到点就返回，不等慢的提供者")
            self.assertTrue(out["partial"])
            g = self.groups(out)
            self.assertTrue(g["zzslow"]["partial"])
            self.assertEqual(g["zzslow"]["error"], "超时")
            self.assertTrue(g["chat"]["items"], "其他类型照常返回")
            self.assertFalse(g["chat"]["partial"])
        finally:
            gate.set()
            caps._CAPS.pop("search.source.zzslow", None)

    def test_provider_error_isolated(self):
        seed()

        def boom(args, ctx):
            raise RuntimeError("坏了")
        search.register_source("zzboom", boom, "坏的", order=99)
        try:
            out = search.search("报价")
            g = self.groups(out)
            self.assertFalse(g["zzboom"]["ok"])
            self.assertIn("chat", g)
        finally:
            caps._CAPS.pop("search.source.zzboom", None)

    def test_provider_items_are_sanitized(self):
        def evil(args, ctx):
            return {"items": [
                {"id": "1", "title": "报价 <img src=x onerror=alert(1)>", "url": "javascript:alert(1)", "time": 5},
                {"id": "2", "title": "报价\x00\x07控制字符", "url": "//evil.example/x"},
                {"id": "3", "title": "不含关键词", "url": "/?mode=home"},          # 内核再核一遍：不命中的丢掉
                {"id": "4", "title": "报价 ok", "url": "/?mode=home", "time": "abc"},
                "不是对象"]}
        search.register_source("zzevil", evil, "测试", order=99)
        try:
            g = self.groups(search.search("报价", ["zzevil"]))["zzevil"]
            self.assertEqual([it["id"] for it in g["items"]], ["1", "2", "4"])
            self.assertEqual(g["items"][0]["url"], "")
            self.assertEqual(g["items"][1]["url"], "")
            self.assertNotIn("\x00", g["items"][1]["title"])
            self.assertEqual(g["items"][2]["time"], 0)
            self.assertEqual(g["items"][2]["url"], "/?mode=home")
        finally:
            caps._CAPS.pop("search.source.zzevil", None)

    def test_snippet_and_marks(self):
        text = "前" * 80 + "关键 KeyWord 在这里" + "后" * 200
        s, marks = search.snippet(text, search.parse_words("keyword 关键"))
        self.assertTrue(s.startswith("…") and s.endswith("…"))
        self.assertLessEqual(len(s), search.SNIPPET_LEN + 2)
        self.assertEqual([s[a:b] for a, b in marks], ["关键", "KeyWord"])
        # 码位下标（emoji 算一个），前端负责转 UTF-16
        s2, m2 = search.snippet("😀😀abc😀 ABC", ["abc"])
        self.assertEqual(m2, [[2, 5], [7, 10]])
        # 没命中正文时给开头
        s3, m3 = search.snippet("只有标题命中", ["xyz"])
        self.assertEqual((s3, m3), ("只有标题命中", []))
        # casefold 才相等的字（ß → ss）也能标
        s4, m4 = search.snippet("Straße 路", search.parse_words("STRASSE"))
        self.assertEqual(len(m4), 1)
        self.assertEqual(s4[m4[0][0]:m4[0][1]], "Straße")

    def test_mindmap_pack_disabled_not_searched(self):
        seed()
        with patch.object(ext, "_packs_state", return_value={"mindmap": False, "files": False, "notes": False}):
            ext._enabled_cache["map"] = None
            out = search.search("报价")
            types = [t["type"] for t in out["types"]]
            for t in ("mindmap", "files", "notes"):
                self.assertNotIn(t, types)
                self.assertNotIn(t, self.groups(out))
            self.assertIn("chat", self.groups(out))
            # 工作记录在随手记停用时跳旧页面并高亮
            self.assertTrue(self.groups(out)["work_records"]["items"][0]["url"].startswith("/?mode=records&hl="))
        ext._enabled_cache["map"] = None
        self.assertIn("mindmap", [t["type"] for t in search.search("报价")["types"]])

    def test_mindmap_title_does_not_flood_nodes(self):
        store.mindmap_save(make_map("年度计划 Alpha", [node(A, "一"), node(B, "二", 300, 200)]))
        g = self.groups(search.search("alpha"))["mindmap"]
        self.assertEqual([it["url"] for it in g["items"]], ["/?mode=mindmap&map=main"])
        # 导图名 + 节点文字合起来才凑齐关键词，也能命中节点
        store.mindmap_save(make_map("年度计划 Alpha", [node(A, "预算"), node(B, "二", 300, 200)], revision=1))
        urls = [it["url"] for it in self.groups(search.search("alpha 预算"))["mindmap"]["items"]]
        self.assertEqual(urls, ["/?mode=mindmap&map=main&node=" + A])

    def test_chat_attachment_name_and_groups(self):
        chat.chat_append(AG, "user", "", file={"name": "季度报价.pdf", "url": "/api/chat/file/%s.pdf" % ("d" * 32), "size": 3})
        it = self.groups(search.search("季度报价"))["chat"]["items"][0]
        self.assertIn("季度报价.pdf", it["snippet"])

    def test_chat_cache_invalidates_on_mtime(self):
        chat.chat_append(AG, "user", "第一条 苹果")
        self.assertEqual(len(self.groups(search.search("苹果"))["chat"]["items"]), 1)
        time.sleep(0.01)
        chat.chat_append(AG, "user", "第二条 苹果")
        self.assertEqual(len(self.groups(search.search("苹果"))["chat"]["items"]), 2)
        self.assertEqual(len(search._chat_cache.data), 1)

    def test_large_chat_performance(self):
        """生成 8 个会话 × 20000 条（约 650 万字、20MB+ JSON），冷启动也在时间预算内，热缓存更快；命中最旧的消息也能找到。"""
        convs = [a[0] for a in chat.CHAT_AGENTS][:4]
        gids = []
        for i in range(8 - len(convs)):
            gids.append("g-%08x" % (0xabc000 + i))
        groups = [{"id": g, "name": "测试群%d" % i, "members": [AG], "lead": "", "hop_max": 3} for i, g in enumerate(gids)]
        os.makedirs(chat.CHAT_HISTORY_DIR, exist_ok=True)
        with open(chat.GROUPS_FILE, "w", encoding="utf-8") as f:
            json.dump(groups, f, ensure_ascii=False)
        filler = "今天讨论一下物料价格和库存安排，顺便看看物流的情况。"
        n = 20000
        for k, conv in enumerate(convs + gids):
            msgs = [{"id": i + 1, "from": "user" if i % 2 else AG, "text": "%s 第%d条" % (filler, i), "ts": 1700000000 + i}
                    for i in range(n)]
            msgs[3]["text"] = "很早以前的 稀有词ZETA%d 在这里" % k
            with open(chat.chat_history_path(conv), "w", encoding="utf-8") as f:
                json.dump(msgs, f, ensure_ascii=False)
        size = sum(os.path.getsize(chat.chat_history_path(c)) for c in convs + gids)
        self.assertGreater(size, 15 * 1024 * 1024)
        t0 = time.monotonic()
        out = search.search("稀有词zeta", ["chat"], limit=20, budget=search.BUDGET)
        cold = time.monotonic() - t0
        g = self.groups(out).get("chat")
        self.assertLess(cold, search.BUDGET + 0.6, "冷启动在预算内返回（%.2fs）" % cold)
        if not out["partial"]:
            self.assertEqual(len(g["items"]), 8)
        t1 = time.monotonic()
        out2 = search.search("稀有词zeta", ["chat"], limit=20)
        warm = time.monotonic() - t1
        self.assertFalse(out2["partial"], "缓存热了之后不会超时")
        self.assertEqual(len(self.groups(out2)["chat"]["items"]), 8)
        self.assertLess(warm, 0.5, "热缓存搜索 %.3fs" % warm)
        # 常见词：每类有上限，不会把几万条都拿出来
        t2 = time.monotonic()
        out3 = search.search("库存", ["chat"], limit=8)
        self.assertLess(time.monotonic() - t2, 0.5)
        g3 = self.groups(out3)["chat"]
        self.assertEqual(len(g3["items"]), 8)
        self.assertTrue(g3["more"])
        # 缓存总量有上限：上限调小后按最近最少用淘汰，搜索结果不变
        self.assertLessEqual(search._chat_cache.chars, search.CHAT_CACHE_CHARS)
        with patch.object(search, "CHAT_CACHE_CHARS", 4000000):
            search._chat_cache.clear()
            out4 = search.search("稀有词zeta", ["chat"], limit=20, budget=5)
            self.assertEqual(len(self.groups(out4)["chat"]["items"]), 8)
            self.assertLessEqual(search._chat_cache.chars, 4000000)
            self.assertLess(len(search._chat_cache.data), 8)
        print("\n[perf] 聊天 %.1f MB：冷 %.2fs，热 %.3fs" % (size / 1048576.0, cold, warm))

    def test_chat_budget_stops_early(self):
        """时间预算很小时聊天提供者会自己停下来，标 partial。"""
        os.makedirs(chat.CHAT_HISTORY_DIR, exist_ok=True)
        msgs = [{"id": i + 1, "from": "user", "text": "内容 %d" % i, "ts": i} for i in range(20000)]
        for conv in [a[0] for a in chat.CHAT_AGENTS][:2]:
            with open(chat.chat_history_path(conv), "w", encoding="utf-8") as f:
                json.dump(msgs, f)
        out = search._src_chat({"q": "x", "words": ["内容"], "limit": 5, "until": time.time() - 1}, None)
        self.assertTrue(out["partial"])


class PluginProviderTest(Base):
    def test_pack_provider_contract(self):
        """包登记 search.source.<类型>：停用就不参与（files 包是真实例子）。"""
        seed()
        cap = caps.get("search.source.files")
        self.assertEqual(cap["provider"], "files")
        self.assertFalse(cap["agent"], "搜索提供者不单独作为 Agent 工具")
        self.assertIn("files", self.groups(search.search("报价单")))
        with patch.object(ext, "_packs_state", return_value=dict(PACKS_ON, files=False)):
            ext._enabled_cache["map"] = None
            self.assertNotIn("files", self.groups(search.search("报价单")))
        ext._enabled_cache["map"] = None

    def test_user_plugin_search_capability(self):
        """用户插件：provides 里的 <插件 id>.search（read）就是它的搜索提供者；停用不参与。"""
        calls = []

        def handler(args, ctx):
            calls.append(dict(args))
            return {"ok": True, "items": [{"id": "v-1", "title": "华东报价拜访", "text": "谈了报价", "url": "/?mode=plugins&view=visits"},
                                           {"id": "v-2", "title": "无关", "url": "/x"}]}
        caps.register("visits.search", handler, "plugin:visits", label="客户拜访",
                      schema={"q": {"type": "string", "required": True, "max": 200}, "limit": {"type": "integer", "min": 1, "max": 50}})
        status = {"v": "on"}
        try:
            with patch.object(plugin_host, "plugin_status", side_effect=lambda pid: status["v"] if pid == "visits" else "off"), \
                    patch.object(plugin_host, "plugin_name", side_effect=lambda pid: "客户拜访" if pid == "visits" else pid):
                out = search.search("报价")
                g = self.groups(out)
                self.assertIn("visits", g)
                self.assertEqual([it["id"] for it in g["visits"]["items"]], ["v-1"])
                self.assertEqual(g["visits"]["label"], "客户拜访")
                self.assertEqual(calls[-1], {"q": "报价", "limit": search.DEFAULT_LIMIT})
                status["v"] = "off"
                self.assertNotIn("visits", self.groups(search.search("报价")))
                self.assertNotIn("visits", [t["type"] for t in search.search("报价")["types"]])
        finally:
            caps._CAPS.pop("visits.search", None)


class CapabilityTest(Base):
    def test_search_query_capability(self):
        seed()
        cap = caps.get("search.query")
        self.assertEqual((cap["mode"], cap["provider"], cap["agent"]), ("read", "core", True))
        code, out = caps.call("agent:" + AG, "search.query", {"q": "报价", "types": "chat,todos", "limit": 3})
        self.assertEqual(code, 200, out)
        self.assertEqual(sorted(g["type"] for g in out["groups"]), ["chat", "todos"])
        it = out["groups"][0]["items"][0]
        self.assertEqual(sorted(it), sorted(k for k in ("id", "title", "snippet", "sub", "url", "time", "date") if k in it))
        code, out = caps.call("pack:notes", "search.query", {"q": "报价", "types": ["files"]})
        self.assertEqual(code, 200)
        self.assertEqual([g["type"] for g in out["groups"]], ["files"])
        self.assertEqual(caps.call("agent:" + AG, "search.query", {})[0], 400)
        self.assertEqual(caps.call("agent:" + AG, "search.query", {"q": "x", "limit": 99})[0], 400)
        # 出现在 Agent 工具清单里；search.source.* 不出现
        from wbcore.plugins import agent_tools
        names = [t.get("capability") or t.get("name") for t in agent_tools.tools(AG).get("tools", [])]
        self.assertIn("search.query", names)
        self.assertFalse([n for n in names if str(n).startswith("search.source.")])


# ---------------------------------------------------------------------------------------------- HTTP
class HttpBase(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.token = "search-test-session"
        app.AUTH["is_default"] = False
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
        super().tearDownClass()

    def get(self, path, auth=True, csrf=True):
        headers = {"Connection": "close"}
        if auth:
            headers["Cookie"] = "wb_sess=" + self.token
        if csrf:
            headers["X-WB"] = "1"
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request("GET", path, headers=headers)
        r = conn.getresponse()
        raw = r.read()
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, {"raw": raw.decode("utf-8", "replace")}


class HttpTest(HttpBase):
    def q(self, s):
        return urllib.parse.quote(s)

    def test_api_search(self):
        seed()
        code, out = self.get("/api/search?q=" + self.q("Nova 报价") + "&types=todos,chat&limit=5")
        self.assertEqual(code, 200)
        self.assertTrue(out["ok"])
        self.assertEqual(sorted(g["type"] for g in out["groups"]), ["chat", "todos"])
        self.assertEqual(out["words"], ["nova", "报价"])
        code, out = self.get("/api/search?q=")
        self.assertEqual((code, out["groups"]), (200, []))
        self.assertTrue(out["types"], "空搜索也给可用类型")

    def test_auth_and_validation(self):
        self.assertEqual(self.get("/api/search?q=x", auth=False)[0], 401)
        self.assertEqual(self.get("/api/search?q=x", csrf=False)[0], 403)
        self.assertEqual(self.get("/api/search?q=" + "x" * 201)[0], 400)
        self.assertEqual(self.get("/api/search?q=x&limit=0")[0], 400)
        self.assertEqual(self.get("/api/search?q=x&limit=abc")[0], 400)
        self.assertEqual(self.get("/api/search?q=x&limit=51")[0], 400)

    def test_xss_payload_returned_as_plain_text(self):
        evil = '<img src=x onerror="alert(1)">报价<script>alert(2)</script>'
        todos.todo_save({"title": evil})
        code, out = self.get("/api/search?q=" + self.q("报价"))
        self.assertEqual(code, 200)
        it = self.groups(out)["todos"]["items"][0]
        self.assertEqual(it["title"], evil, "接口返回原文（JSON），不在服务端拼 HTML")
        a, b = it["title_marks"][0]
        self.assertEqual(it["title"][a:b], "报价")

    def test_shell_has_search_button_and_script(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request("GET", "/?mode=home&_wb_player_frame=1", headers={"Cookie": "wb_sess=" + self.token})
        html = conn.getresponse().read().decode("utf-8")
        conn.close()
        self.assertIn('id="wbSearchBtn"', html)
        self.assertIn("/static/wb-search.js?v=" + app.WB_SEARCH_VER, html)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request("GET", "/static/wb-search.js?v=" + app.WB_SEARCH_VER)
        r = conn.getresponse()
        body = r.read()
        conn.close()
        self.assertEqual(r.status, 200)
        self.assertIn(b"WBSearch", body)
        # 播放器宿主页把 Ctrl+K 转给工作台页面
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        conn.request("GET", "/?mode=home", headers={"Cookie": "wb_sess=" + self.token})
        host = conn.getresponse().read().decode("utf-8")
        conn.close()
        self.assertIn("WBSearch.toggle", host)


# ---------------------------------------------------------------------------------------------- 浏览器
@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 Playwright + /usr/bin/chromium")
class BrowserTest(HttpBase):
    shots = os.environ.get("SEARCH_SHOTS_DIR", "")

    def shot(self, page, name):
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            page.screenshot(path=os.path.join(self.shots, name))

    def launch(self, p, viewport):
        browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
        ctx = browser.new_context(viewport=viewport, has_touch=viewport["width"] < 500, is_mobile=viewport["width"] < 500)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        return browser, page, errors

    def shell(self, page):
        """播放器宿主里的工作台页面（当前那个 iframe）。"""
        page.wait_for_function("(function(){var f=document.getElementById('wbPlayerFrame');try{return f&&f.contentWindow.WBSearch&&f.contentDocument.readyState!=='loading';}catch(e){return false;}})()",
                               timeout=15000)
        return page.frame_locator("#wbPlayerFrame"), page.frame(url=lambda u: "_wb_player_frame=1" in u and "about:blank" not in u)

    def frame_eval(self, page, js):
        return page.evaluate("(function(){var w=document.getElementById('wbPlayerFrame').contentWindow;return (function(){" + js + "}).call(w);})()")

    def wait_open(self, page):
        page.wait_for_function("(function(){try{var w=document.getElementById('wbPlayerFrame').contentWindow;return w.WBSearch.isOpen()&&w.document.querySelector('#wbsMask.open');}catch(e){return false;}})()",
                               timeout=5000)

    def wait_results(self, page, n=1):
        page.wait_for_function("(function(){try{var d=document.getElementById('wbPlayerFrame').contentDocument;return d.querySelectorAll('#wbsList .wbs-it[href]').length>=%d;}catch(e){return false;}})()" % n,
                               timeout=8000)

    def flow(self, viewport, prefix):
        ids = seed()
        xss = '<img src=x onerror="window.__xss=1">报价'
        todos.todo_save({"title": xss, "due_date": "2026-12-06"})
        # 消息多一些，定位要滚动
        for i in range(60):
            chat.chat_append(AG, AG, "填充消息 %d" % i)
        target = chat.chat_append(AG, "user", "独一无二的蓝鲸暗号")
        for i in range(60):
            chat.chat_append(AG, AG, "后面的消息 %d" % i)
        mobile = viewport["width"] < 500
        with sync_playwright() as p:
            browser, page, errors = self.launch(p, viewport)
            page.goto(self.base + "/?mode=home", wait_until="domcontentloaded")
            fl, _fr = self.shell(page)
            self.assertTrue(fl.locator("#wbSearchBtn").is_visible(), "顶栏有搜索入口")
            if mobile:
                self.assertFalse(fl.locator("#wbSearchBtn .hide-m").first.is_visible(), "手机上只有图标")
                fl.locator("#wbSearchBtn").click()
            else:
                page.keyboard.press("Control+k")      # 焦点在宿主页：宿主转给工作台页面
            self.wait_open(page)
            self.shot(page, prefix + "-1-open.png")
            # 关闭再用 Ctrl+K（焦点在工作台页面里）打开
            fl.locator("#wbsIn").press("Escape")
            page.wait_for_function("!document.getElementById('wbPlayerFrame').contentWindow.WBSearch.isOpen()")
            fl.locator("body").press("Control+k")
            self.wait_open(page)
            # 输入出结果（防抖）：每类分组、chip
            fl.locator("#wbsIn").fill("报价")
            self.wait_results(page, 5)
            heads = fl.locator("#wbsList .wbs-gh").all_inner_texts()
            for label in ("导图", "待办", "日程", "工作记录", "聊天", "文件", "随手记"):
                self.assertTrue(any(h.startswith(label) for h in heads), (label, heads))
            self.assertGreaterEqual(fl.locator("#wbsList mark").count(), 5, "命中词高亮")
            # XSS：标题原样显示成文字，不执行
            self.assertTrue(fl.locator("#wbsList .wbs-it", has_text='<img src=x onerror="window.__xss=1">').count() >= 1)
            self.assertEqual(fl.locator("#wbsList img").count(), 0)
            self.assertIsNone(self.frame_eval(page, "return window.__xss;"))
            self.shot(page, prefix + "-2-results.png")
            box = fl.locator("#wbsBox").bounding_box()
            self.assertLessEqual(box["x"] + box["width"], viewport["width"] + 1, "面板不超出屏幕")
            # chip 筛选
            fl.locator(".wbs-chip[data-type='chat']").click()
            page.wait_for_function("(function(){var d=document.getElementById('wbPlayerFrame').contentDocument;var h=d.querySelectorAll('#wbsList .wbs-gh');return h.length===1&&h[0].textContent.indexOf('聊天')===0;})()",
                                   timeout=5000)
            fl.locator(".wbs-chip[data-type='']").click()
            self.wait_results(page, 5)
            # 键盘：↓ 选第二条，↑ 回第一条
            fl.locator("#wbsIn").press("ArrowDown")
            self.assertEqual(fl.locator(".wbs-it.on").get_attribute("data-i"), "1")
            fl.locator("#wbsIn").press("ArrowUp")
            self.assertEqual(fl.locator(".wbs-it.on").get_attribute("data-i"), "0")
            fl.locator("#wbsIn").press("ArrowUp")    # 循环到最后一条
            self.assertEqual(int(fl.locator(".wbs-it.on").get_attribute("data-i")), fl.locator("#wbsList .wbs-it").count() - 1)
            # 精确搜导图节点 → 回车跳过去，选中并居中
            fl.locator("#wbsIn").fill("跟进节点")
            page.wait_for_function("(function(){var d=document.getElementById('wbPlayerFrame').contentDocument;var a=d.querySelector('#wbsList .wbs-it.on');return a&&(a.getAttribute('href')||'').indexOf('node=%s')>0;})()" % A,
                                   timeout=8000)
            fl.locator("#wbsIn").press("Enter")
            page.wait_for_function("(function(){try{var d=document.getElementById('wbPlayerFrame').contentDocument;return !!d.querySelector('.mm-node.selected[data-id=\"%s\"]');}catch(e){return false;}})()" % A,
                                   timeout=15000)
            self.assertIn("mode=mindmap", page.evaluate("location.search"))
            fl = page.frame_locator("#wbPlayerFrame")
            self.assertIn("跟进节点", fl.locator("#mmNotice").inner_text())
            # 节点在画布中间附近
            nb = fl.locator('.mm-node[data-id="%s"] rect' % A).bounding_box()
            cb = fl.locator("#mmCanvas").bounding_box()
            self.assertLess(abs((nb["x"] + nb["width"] / 2) - (cb["x"] + cb["width"] / 2)), cb["width"] * 0.2)
            self.shot(page, prefix + "-3-mindmap.png")
            # 最近搜索记在 localStorage
            recent = json.loads(self.frame_eval(page, "return localStorage.getItem('wb_search_recent');"))
            self.assertEqual(recent[0], "跟进节点")
            # 在导图页再打开：空输入时显示最近搜索
            self.shell(page)
            fl = page.frame_locator("#wbPlayerFrame")
            fl.locator("body").press("Control+k")
            self.wait_open(page)
            self.assertIn("跟进节点", fl.locator("#wbsList").inner_text())
            # 搜聊天消息 → 点击跳到会话并滚到那条
            fl.locator("#wbsIn").fill("蓝鲸暗号")
            self.wait_results(page, 1)
            fl.locator("#wbsList .wbs-it[href*='msg=%d']" % target).click()
            page.wait_for_function("(function(){try{var d=document.getElementById('wbPlayerFrame').contentDocument;var c=d.querySelector('iframe.embed-frame');return c&&c.contentDocument.querySelector('#msgs [data-id=\"%d\"].hit');}catch(e){return false;}})()" % target,
                                   timeout=15000)
            fl = page.frame_locator("#wbPlayerFrame")
            chatf = fl.frame_locator("iframe.embed-frame")
            row = chatf.locator('#msgs [data-id="%d"]' % target)
            rb, mb = row.bounding_box(), chatf.locator("#msgs").bounding_box()
            self.assertTrue(mb["y"] <= rb["y"] and rb["y"] + rb["height"] <= mb["y"] + mb["height"] + 1, "消息滚到可见区域")
            self.shot(page, prefix + "-4-chat.png")
            # 在聊天 iframe 里按 Ctrl+K 也能唤出外壳的搜索
            chatf.locator("#input").click()
            chatf.locator("#input").press("Control+k")
            self.wait_open(page)
            self.assertTrue(fl.locator("#wbsIn").evaluate("e=>e===document.activeElement"))
            fl.locator("#wbsIn").press("Escape")
            page.wait_for_function("!document.getElementById('wbPlayerFrame').contentWindow.WBSearch.isOpen()")
            # 待办：跳到首页那一天并高亮
            fl.locator("body").press("Control+k")
            self.wait_open(page)
            fl.locator("#wbsIn").fill("跟进 nova")
            self.wait_results(page, 2)
            fl.locator(".wbs-chip[data-type='todos']").click()     # 导图节点也命中，用 chip 只看待办
            page.wait_for_function("(function(){var d=document.getElementById('wbPlayerFrame').contentDocument;var a=d.querySelector('#wbsList .wbs-it.on');return a&&(a.getAttribute('href')||'').indexOf('todo=%s')>0;})()" % ids["todo"],
                                   timeout=8000)
            fl.locator("#wbsIn").press("Enter")
            page.wait_for_function("(function(){try{var d=document.getElementById('wbPlayerFrame').contentDocument;return !!d.querySelector('.cal-todo-item.cal-todo-hit[data-id=\"%s\"]');}catch(e){return false;}})()" % ids["todo"],
                                   timeout=15000)
            self.shot(page, prefix + "-5-todo.png")
            self.assertEqual([e for e in errors if "avatar-muse" not in e], [])
            browser.close()

    def test_shortcut_from_replaced_iframe_targets_current_page(self):
        with sync_playwright() as p:
            browser, page, errors = self.launch(p, {"width": 1280, "height": 820})
            page.goto(self.base + "/?mode=home", wait_until="domcontentloaded")
            self.shell(page)
            page.evaluate("""() => {
              var old = document.getElementById('wbPlayerFrame');
              window.__wbsRaceOldFrame = old;
              var nativeTimeout = window.setTimeout;
              window.setTimeout = function (fn, delay) {
                if (delay === 180) { return nativeTimeout.call(window, fn, 1200); }
                return nativeTimeout.apply(window, arguments);
              };
              var a = old.contentDocument.createElement('a');
              a.href = '/?mode=mindmap&_wb_player_frame=1';
              old.contentDocument.body.appendChild(a);
              a.click();
            }""")
            page.wait_for_function("""() => {
              var old = window.__wbsRaceOldFrame;
              var current = document.getElementById('wbPlayerFrame');
              try {
                return old && old !== current && old.parentNode &&
                  current.contentWindow.location.search.indexOf('mode=mindmap') >= 0 &&
                  current.contentWindow.WBSearch;
              } catch (e) { return false; }
            }""", timeout=15000)
            outcome = page.evaluate("""() => {
              var old = window.__wbsRaceOldFrame;
              var current = document.getElementById('wbPlayerFrame').contentWindow;
              var event = new old.contentWindow.KeyboardEvent('keydown', {
                key: 'k', ctrlKey: true, bubbles: true, cancelable: true
              });
              old.contentDocument.dispatchEvent(event);
              return {currentOpen: current.WBSearch.isOpen(), oldOpen: old.contentWindow.WBSearch.isOpen(),
                prevented: event.defaultPrevented};
            }""")
            self.assertTrue(outcome["prevented"], outcome)
            self.assertTrue(outcome["currentOpen"], "旧 iframe 中的快捷键应打开当前 mindmap 页搜索")
            self.assertFalse(outcome["oldOpen"], "旧 iframe 不应打开已过期的搜索面板")
            self.assertEqual([e for e in errors if "avatar-muse" not in e], [])
            browser.close()

    def test_desktop(self):
        self.flow({"width": 1280, "height": 820}, "desktop")

    def test_mobile_390(self):
        self.flow({"width": 390, "height": 844}, "mobile")

    def test_highlight_helper_escapes(self):
        with sync_playwright() as p:
            browser, page, errors = self.launch(p, {"width": 800, "height": 600})
            page.goto(self.base + "/?mode=home&_wb_player_frame=1", wait_until="domcontentloaded")
            page.wait_for_function("!!window.WBSearch")
            out = page.evaluate("WBSearch._hl('<b>x</b>报价\"', [[8,10]])")
            self.assertEqual(out, "&lt;b&gt;x&lt;/b&gt;<mark>报价</mark>&quot;")
            # 码位 → UTF-16：emoji 后面的位置对得上
            self.assertEqual(page.evaluate("WBSearch._hl('😀ab', [[1,3]])"), "😀<mark>ab</mark>")
            # 越界、倒序、重叠的位置忽略，不抛错
            self.assertEqual(page.evaluate("WBSearch._hl('abc', [[2,1],[0,99],['x',1],[0,1],[0,2]])"), "<mark>a</mark>bc")
            browser.close()


if __name__ == "__main__":
    unittest.main()
