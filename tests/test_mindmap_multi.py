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
"""思维导图多张存储（2026-11-30）：迁移、增删改查、冲突、id 校验、上限、最近删除、Agent 按导图隔离、能力、浏览器。

浏览器用例要 Playwright + /usr/bin/chromium，没有就跳过；设 MM_SHOTS_DIR=/tmp/shots_multi 时顺便截图。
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
from wbcore import mindmap as store
from wbcore.chat import CHAT_AGENTS
from wbcore.plugins import capabilities as caps
from wbcore.plugins import packs as ext_module
from packs.mindmap import agent as mm_agent
from packs.mindmap import core as mm_core
from packs.mindmap import tasks as mm_tasks

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

A, B, C = "a" * 32, "b" * 32, "c" * 32
RID = "e" * 32


def make_map(title, nodes=(), edges=(), revision=0):
    return {"schema_version": 1, "revision": revision, "title": title,
            "nodes": [dict(n) for n in nodes], "edges": [dict(e) for e in edges]}


def node(nid, text, x=600, y=400, color="teal"):
    return {"id": nid, "text": text, "x": x, "y": y, "color": color}


LEGACY = make_map("旧实例导图", [node(A, "保留的数据", 123, 456)], revision=7)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-mindmap-multi-")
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

    def write_legacy(self, data):
        raw = data if isinstance(data, (bytes, str)) else json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        with open(store.MINDMAP_FILE, "wb") as f:
            f.write(raw.encode("utf-8") if isinstance(raw, str) else raw)
        return raw

    def main_path(self):
        return os.path.join(store.maps_dir(), "main.json")

    def read_json(self, path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)


# ---------------------------------------------------------------------------------------------- 迁移
class MigrationTest(Base):
    def test_legacy_file_migrates_to_main_and_keeps_backup(self):
        raw = self.write_legacy(LEGACY)
        self.assertEqual(store.mindmap_load(), LEGACY)
        self.assertEqual(store.mindmap_load("main"), LEGACY)
        self.assertFalse(os.path.exists(store.MINDMAP_FILE))
        with open(store.MINDMAP_FILE + ".migrated", encoding="utf-8") as f:
            self.assertEqual(f.read(), raw, "旧文件原样改名留备份")
        self.assertEqual(self.read_json(self.main_path()), LEGACY)
        self.assertEqual(os.stat(self.main_path()).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(store.MINDMAP_FILE + ".migrated").st_mode & 0o777, 0o600)
        self.assertEqual([m["id"] for m in store.mindmap_list()], ["main"])
        saved = store.mindmap_save(dict(LEGACY, title="迁移后再改"))
        self.assertEqual(saved["revision"], 8, "revision 接着旧文件往下数")
        self.assertEqual(self.read_json(self.main_path())["title"], "迁移后再改")

    def test_no_legacy_file_gives_blank_virtual_main(self):
        m = store.mindmap_load()
        self.assertEqual((m["revision"], m["nodes"]), (0, []))
        self.assertFalse(os.path.exists(self.main_path()), "只读不建文件")
        rows = store.mindmap_list()
        self.assertEqual(rows[0]["id"], "main")
        self.assertTrue(rows[0]["virtual"])
        self.assertFalse(os.path.exists(store.MINDMAP_FILE + ".migrated"))

    def test_repeated_start_is_idempotent(self):
        self.write_legacy(LEGACY)
        for _ in range(3):
            store._migrate_failed["sig"] = None      # 模拟重启
            self.assertEqual(store.mindmap_load(), LEGACY)
        self.assertEqual(sorted(os.listdir(store.maps_dir())), ["main.json"])
        backups = [n for n in os.listdir(self.temp.name) if n.startswith("mindmap.json")]
        self.assertEqual(backups, ["mindmap.json.migrated"])
        # 上次写完新文件、没来得及改名：同样内容只改名，不多出导图；已有 .migrated 时带时间戳另存
        self.write_legacy(LEGACY)
        store._migrate_failed["sig"] = None
        self.assertEqual(store.mindmap_load(), LEGACY)
        self.assertEqual(len(store.mindmap_list()), 1)
        backups = sorted(n for n in os.listdir(self.temp.name) if n.startswith("mindmap.json"))
        self.assertEqual(len(backups), 2)
        self.assertTrue(backups[1].startswith("mindmap.json.migrated-"))
        # 回滚旧版后旧文件又被改过：旧文件内容另存成一张新导图，不覆盖 main，也不丢
        other = make_map("回滚期间改的", [node(B, "回滚期间的想法")], revision=2)
        self.write_legacy(other)
        store._migrate_failed["sig"] = None
        self.assertEqual(store.mindmap_load(), LEGACY)
        titles = sorted(m["title"] for m in store.mindmap_list())
        self.assertEqual(titles, ["回滚期间改的（旧版文件）", "旧实例导图"])
        copy = [m for m in store.mindmap_list() if m["id"] != "main"][0]
        self.assertEqual(store.mindmap_load(copy["id"])["nodes"], other["nodes"])
        self.assertFalse(os.path.exists(store.MINDMAP_FILE))

    def test_corrupt_legacy_file_is_kept_and_main_falls_back_to_it(self):
        self.write_legacy(b"{not json")
        with patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "无法读取"):
                store.mindmap_load()
            self.assertTrue(os.path.exists(store.MINDMAP_FILE), "损坏的旧文件原地保留")
            self.assertFalse(os.path.exists(self.main_path()))
            rows = store.mindmap_list()
            self.assertEqual(rows[0]["id"], "main")
            self.assertTrue(rows[0]["broken"])
            mid, _m = store.mindmap_create("新的一张")       # 其他导图照常能用
            self.assertEqual(store.mindmap_load(mid)["title"], "新的一张")
        # 修好旧文件后下一次访问就迁移
        self.write_legacy(LEGACY)
        self.assertEqual(store.mindmap_load(), LEGACY)
        self.assertFalse(os.path.exists(store.MINDMAP_FILE))
        self.assertEqual(self.read_json(self.main_path()), LEGACY)

    def test_migration_write_failure_falls_back_to_legacy_file(self):
        self.write_legacy(LEGACY)
        real = store._write_path

        def boom(path, data):
            if path.endswith("main.json"):
                raise OSError("磁盘满")
            return real(path, data)
        with patch.object(store, "_write_path", side_effect=boom), patch("builtins.print"):
            self.assertEqual(store.mindmap_load(), LEGACY)
            saved = store.mindmap_save(dict(LEGACY, title="回退期间保存"))
        self.assertEqual(saved["revision"], 8)
        self.assertEqual(self.read_json(store.MINDMAP_FILE)["title"], "回退期间保存", "迁移没成功时 main 继续写旧文件")
        self.assertFalse(os.path.exists(self.main_path()))
        self.assertFalse(os.path.exists(store.MINDMAP_FILE + ".migrated"), "迁移没成功就不改名")
        store._migrate_failed["sig"] = None
        self.assertEqual(store.mindmap_load()["title"], "回退期间保存")
        self.assertTrue(os.path.exists(self.main_path()))
        self.assertFalse(os.path.exists(store.MINDMAP_FILE))

    def test_legacy_agent_undo_and_tasks_belong_to_main(self):
        self.write_legacy(LEGACY)
        with open(os.path.join(self.temp.name, "mindmap_agent_undo.json"), "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "applied_revision": 7, "before": make_map("应用前"), "agent": self.a1,
                       "request_id": RID}, f)
        self.assertTrue(mm_agent.undo_status()["available"])
        self.assertTrue(mm_agent.undo_status("main")["available"])
        mid, _m = store.mindmap_create("别的")
        self.assertFalse(mm_agent.undo_status(mid)["available"])
        self.assertEqual(mm_tasks.map_of({"request_id": RID}), "main")


# ---------------------------------------------------------------------------------------------- 存储
class StoreTest(Base):
    def test_crud_copy_rename_conflict_delete_restore_purge(self):
        mid, m = store.mindmap_create("第二张")
        self.assertRegex(mid, r"^m[0-9a-f]{12}$")
        self.assertEqual((m["title"], m["revision"], m["nodes"]), ("第二张", 0, []))
        self.assertEqual(os.stat(os.path.join(store.maps_dir(), mid + ".json")).st_mode & 0o777, 0o600)
        saved = store.mindmap_save(make_map("第二张", [node(A, "根")]), mid)
        self.assertEqual(saved["revision"], 1)
        with self.assertRaises(store.MindMapConflict) as ctx:
            store.mindmap_save(make_map("旧标签页", revision=0), mid)
        self.assertEqual(ctx.exception.current["revision"], 1)
        self.assertEqual(store.mindmap_load()["nodes"], [], "main 不受影响")
        copy_id, copy = store.mindmap_create(copy_from=mid)
        self.assertEqual((copy["title"], copy["nodes"], copy["revision"]), ("第二张 副本", saved["nodes"], 0))
        renamed = store.mindmap_rename(mid, "改过的名字", 1)
        self.assertEqual((renamed["title"], renamed["revision"]), ("改过的名字", 2))
        with self.assertRaises(store.MindMapConflict):
            store.mindmap_rename(mid, "又改", 1)
        with self.assertRaisesRegex(ValueError, "导图名称"):
            store.mindmap_rename(mid, "   ")
        self.assertEqual({r["id"] for r in store.mindmap_list()}, {mid, copy_id})
        gone = store.mindmap_delete(mid)
        self.assertEqual(gone["title"], "改过的名字")
        with self.assertRaises(store.MindMapNotFound):
            store.mindmap_load(mid)
        with self.assertRaises(store.MindMapNotFound):
            store.mindmap_save(make_map("x", revision=2), mid)
        trash = store.mindmap_trash_list()
        self.assertEqual([(t["id"], t["title"], t["nodes"]) for t in trash], [(mid, "改过的名字", 1)])
        back_id, back = store.mindmap_restore(trash[0]["trash_id"])
        self.assertEqual((back_id, back["title"], back["revision"]), (mid, "改过的名字", 2))
        self.assertEqual(store.mindmap_trash_list(), [])
        gone = store.mindmap_delete(mid)
        store.mindmap_purge(gone["trash_id"])
        self.assertEqual(store.mindmap_trash_list(), [])
        self.assertFalse(any(n.startswith(mid) for n in os.listdir(store.maps_dir())))
        with self.assertRaises(store.MindMapNotFound):
            store.mindmap_purge(gone["trash_id"])

    def test_restore_to_new_id_when_main_was_recreated(self):
        store.mindmap_save(make_map("第一版 main", [node(A, "旧想法")]))
        gone = store.mindmap_delete("main")
        self.assertEqual(store.mindmap_load()["nodes"], [], "删掉 main 后是空白 main")
        store.mindmap_save(make_map("新的 main", [node(B, "新想法")]))
        new_id, restored = store.mindmap_restore(gone["trash_id"])
        self.assertNotEqual(new_id, "main")
        self.assertEqual(restored["title"], "第一版 main")
        self.assertEqual(store.mindmap_load()["title"], "新的 main")
        store.mindmap_delete("main")
        with self.assertRaisesRegex(LookupError, "不用删除"):
            store.mindmap_delete("main")

    def test_invalid_ids_are_rejected(self):
        for bad in ("../x", "A", "a" * 33, "", "-x", "x/y", "x.json", "main\x00", None, 5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                store.valid_map_id(bad)
            with self.assertRaises((ValueError, TypeError)):
                store.mindmap_load(bad)
        with self.assertRaisesRegex(ValueError, "回收项编号无效"):
            store.mindmap_restore("../main@1764400000000")
        self.assertEqual(store.valid_map_id("m_a-1"), "m_a-1")

    def test_map_count_limit(self):
        with patch.object(store, "MINDMAP_MAX_MAPS", 3):
            store.mindmap_save(make_map("main"))
            store.mindmap_create("2")
            three, _ = store.mindmap_create("3")
            with self.assertRaisesRegex(store.MindMapLimit, "上限"):
                store.mindmap_create("4")
            gone = store.mindmap_delete(three)
            store.mindmap_create("4")
            with self.assertRaisesRegex(store.MindMapLimit, "上限"):
                store.mindmap_restore(gone["trash_id"])
        with patch.object(store, "MINDMAP_MAX_TRASH", 1):
            mid, _ = store.mindmap_create("5")
            with self.assertRaisesRegex(store.MindMapLimit, "最近删除"):
                store.mindmap_delete(mid)

    def test_list_sorted_by_update_and_reports_broken_files(self):
        first, _ = store.mindmap_create("先建的")
        second, _ = store.mindmap_create("后建的")
        os.utime(os.path.join(store.maps_dir(), first + ".json"), (time.time() + 5, time.time() + 5))
        rows = store.mindmap_list()
        self.assertEqual([r["id"] for r in rows], [first, second])
        self.assertEqual(set(rows[0]), {"id", "title", "revision", "nodes", "edges", "updated"})
        with open(os.path.join(store.maps_dir(), "mbroken.json"), "w") as f:
            f.write("{")
        rows = store.mindmap_list()
        self.assertTrue([r for r in rows if r["id"] == "mbroken"][0]["broken"])
        with open(os.path.join(store.maps_dir(), "Bad Name.json"), "w") as f:
            f.write("{}")
        self.assertNotIn("Bad Name", [r["id"] for r in store.mindmap_list()])


# ---------------------------------------------------------------------------------------------- HTTP
class HttpBase(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.token = "mindmap-multi-test-session"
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
    def test_write_routes_require_login_csrf_and_same_origin(self):
        for path, body in (("/api/mindmap/create", {"title": "x"}), ("/api/mindmap/rename", {"id": "main", "title": "x"}),
                           ("/api/mindmap/delete", {"id": "main"}), ("/api/mindmap/restore", {"trash_id": "main@1764400000000"}),
                           ("/api/mindmap/purge", {"trash_id": "main@1764400000000"}),
                           ("/api/mindmap/save?id=main", make_map("x"))):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, csrf=False)[0], 403, path)
            self.assertEqual(self.req("POST", path, body, origin="http://evil.example")[0], 403, path)
        for path in ("/api/mindmap/list", "/api/mindmap/trash", "/api/mindmap?id=main"):
            self.assertEqual(self.req("GET", path, auth=False)[0], 401, path)
        self.assertEqual(store.mindmap_list()[0].get("virtual"), True, "被拒的请求一个都没写")

    def test_multi_map_crud_over_http(self):
        status, out = self.req("POST", "/api/mindmap/create", {"title": "客户 A 方案"})
        self.assertEqual(status, 200, out)
        mid = out["id"]
        self.assertEqual(out["summary"]["title"], "客户 A 方案")
        status, out = self.req("POST", "/api/mindmap/save?id=" + mid, make_map("客户 A 方案", [node(A, "报价")]))
        self.assertEqual((status, out["map"]["revision"], out["id"]), (200, 1, mid))
        status, out = self.req("POST", "/api/mindmap/save?id=" + mid, make_map("旧标签页", revision=0))
        self.assertEqual(status, 409)
        self.assertEqual(out["map"]["revision"], 1)
        status, out = self.req("GET", "/api/mindmap?id=" + mid)
        self.assertEqual((status, out["map"]["nodes"][0]["text"]), (200, "报价"))
        status, out = self.req("GET", "/api/mindmap")
        self.assertEqual((status, out["id"], out["map"]["nodes"]), (200, "main", []), "不带 id 还是 main")
        status, out = self.req("POST", "/api/mindmap/create", {"copy_from": mid})
        self.assertEqual((status, out["map"]["title"], len(out["map"]["nodes"])), (200, "客户 A 方案 副本", 1))
        copy_id = out["id"]
        status, out = self.req("POST", "/api/mindmap/rename", {"id": mid, "title": "客户 A 终版", "revision": 1})
        self.assertEqual((status, out["map"]["title"], out["map"]["revision"]), (200, "客户 A 终版", 2))
        status, out = self.req("POST", "/api/mindmap/rename", {"id": mid, "title": "冲突", "revision": 1})
        self.assertEqual(status, 409)
        status, out = self.req("GET", "/api/mindmap/list")
        self.assertEqual(status, 200)
        self.assertEqual({m["id"] for m in out["maps"]}, {mid, copy_id})
        self.assertEqual((out["limit"], out["trash_count"]), (200, 0))
        status, out = self.req("POST", "/api/mindmap/delete", {"id": mid})
        self.assertEqual(status, 200, out)
        trash_id = out["trash_id"]
        self.assertEqual(self.req("GET", "/api/mindmap?id=" + mid)[0], 404)
        status, out = self.req("GET", "/api/mindmap/trash")
        self.assertEqual([t["trash_id"] for t in out["items"]], [trash_id])
        status, out = self.req("POST", "/api/mindmap/restore", {"trash_id": trash_id})
        self.assertEqual((status, out["id"], out["map"]["title"]), (200, mid, "客户 A 终版"))
        status, out = self.req("POST", "/api/mindmap/delete", {"id": copy_id})
        status, out = self.req("POST", "/api/mindmap/purge", {"trash_id": out["trash_id"]})
        self.assertEqual(status, 200)
        self.assertEqual(self.req("GET", "/api/mindmap/trash")[1]["items"], [])
        self.assertEqual(self.req("POST", "/api/mindmap/purge", {"trash_id": out["id"] + "@1764400000000"})[0], 404)

    def test_bad_ids_and_payloads_are_rejected_in_chinese(self):
        for path in ("/api/mindmap?id=../etc", "/api/mindmap?id=MAIN", "/api/mindmap/agent/undo?id=a%2Fb",
                     "/api/mindmap/agent/tasks?id=" + "x" * 33):
            status, out = self.req("GET", path)
            self.assertEqual(status, 400, path)
            self.assertIn("导图编号无效", out["msg"])
        self.assertEqual(self.req("POST", "/api/mindmap/save?id=..%2Fx", make_map("x"))[0], 400)
        self.assertEqual(self.req("POST", "/api/mindmap/save?id=mnotthere", make_map("x"))[0], 404)
        self.assertEqual(self.req("GET", "/api/mindmap?id=mnotthere")[0], 404)
        status, out = self.req("POST", "/api/mindmap/create", {"title": "x", "evil": 1})
        self.assertEqual((status, out["msg"]), (400, "请求格式不正确"))
        self.assertEqual(self.req("POST", "/api/mindmap/create", {"copy_from": "../main"})[0], 400)
        self.assertEqual(self.req("POST", "/api/mindmap/create", {"title": "x" * 81})[0], 400)
        self.assertEqual(self.req("POST", "/api/mindmap/delete", {"id": "main"})[0], 404, "空白 main 不用删")
        self.assertEqual(self.req("POST", "/api/mindmap/restore", {"trash_id": "../x@1"})[0], 400)

    def test_limit_message_over_http(self):
        with patch.object(store, "MINDMAP_MAX_MAPS", 1):
            self.assertEqual(self.req("POST", "/api/mindmap/create", {"title": "1"})[0], 200)
            status, out = self.req("POST", "/api/mindmap/create", {"title": "2"})
        self.assertEqual(status, 400)
        self.assertIn("上限", out["msg"])


# ---------------------------------------------------------------------------------------------- Agent 按导图隔离
class AgentIsolationTest(HttpBase):
    def seed(self):
        store.mindmap_save(make_map("main 导图", [node(A, "main 的根")]))
        mid, _ = store.mindmap_create("第二张")
        store.mindmap_save(make_map("第二张", [node(A, "第二张的根"), node(B, "市场", 900, 400, "blue")],
                                    [{"from": A, "to": B}]), mid)
        return mid

    def selection(self, mid=None, request_id=RID):
        sel = {"request_id": request_id, "base_revision": store.mindmap_load(mid or "main")["revision"],
               "agents": [self.a1],
               "sources": {"map": True, "records": [], "notes": [], "todos": [], "private_chats": [], "groups": []},
               "focus": {"node_id": B, "direction": "", "count_min": 1, "count_max": 3, "depth": 1}}
        return sel

    def test_fork_on_second_map_works_and_does_not_leak(self):
        mid = self.seed()
        main_before = store.mindmap_load()
        sel = self.selection(mid)
        status, preview = self.req("POST", "/api/mindmap/agent/preview?id=" + mid, sel)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["map_id"], mid)
        prompt = preview["previews"][0]["prompt"]
        ctx = json.loads(prompt.split("本次上下文 JSON：\n", 1)[1])
        self.assertEqual((ctx["map_id"], ctx["map_title"]), (mid, "第二张"))
        self.assertEqual(ctx["current_map"]["nodes"][0]["text"], "第二张的根", "上下文是第二张导图，不是 main")
        self.assertNotIn("main 的根", prompt)
        # 同一份 selection 发到 main（?id 不带）：节点 B 在 main 里不存在，分叉直接拒绝
        status, out = self.req("POST", "/api/mindmap/agent/preview", sel)
        self.assertEqual(status, 400)
        # ?id 和 selection.map_id 不一致
        self.assertEqual(self.req("POST", "/api/mindmap/agent/preview?id=" + mid, dict(sel, map_id="main"))[0], 400)
        from wbcore import chat as chat_service
        with patch.object(chat_service, "chat_append", return_value=301), \
                patch.object(mm_agent, "chat_append", return_value=301), \
                patch.object(mm_agent, "agent_unreplied", return_value=False):
            status, sent = self.req("POST", "/api/mindmap/agent/send?id=" + mid,
                                    {"selection": sel, "preview_hash": preview["preview_hash"]})
        self.assertEqual(status, 200, sent)
        self.assertEqual(sent["map_id"], mid)
        self.assertEqual([t["request_id"] for t in self.req("GET", "/api/mindmap/agent/tasks?id=" + mid)[1]["tasks"]], [RID])
        self.assertEqual(self.req("GET", "/api/mindmap/agent/tasks")[1]["tasks"], [], "main 看不到第二张的任务")
        new = "f" * 32
        reply = {"request_id": RID, "base_revision": sel["base_revision"], "summary": "按渠道分",
                 "operations": [{"op": "add_node", "node": {"id": new, "text": "线上"}},
                                {"op": "add_edge", "from": B, "to": new}]}
        msgs = [{"id": 301, "from": "user", "text": prompt},
                {"id": 302, "from": self.a1, "text": json.dumps(reply, ensure_ascii=False)}]
        with patch.object(mm_agent, "chat_load", return_value=msgs):
            status, result = self.req("GET", "/api/mindmap/agent/result?agent=%s&request_id=%s&id=%s" % (self.a1, RID, mid))
            self.assertEqual((status, result["status"], result["map_id"]), (200, "ready", mid), result)
            status, out = self.req("GET", "/api/mindmap/agent/result?agent=%s&request_id=%s&id=main" % (self.a1, RID))
            self.assertEqual(status, 409, "在 main 页面读不到第二张的建议")
            status, out = self.req("POST", "/api/mindmap/agent/apply?id=main",
                                   {"agent": self.a1, "request_id": RID, "indexes": [0, 1]})
            self.assertEqual(status, 409)
            self.assertIn("另一张导图", out["msg"])
            self.assertEqual(store.mindmap_load(), main_before)
            status, out = self.req("POST", "/api/mindmap/agent/apply?id=" + mid,
                                   {"agent": self.a1, "request_id": RID, "indexes": [0, 1]})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["map_id"], mid)
        second = store.mindmap_load(mid)
        self.assertIn("线上", [n["text"] for n in second["nodes"]])
        self.assertEqual(store.mindmap_load(), main_before, "main 一点没变")
        self.assertTrue(self.req("GET", "/api/mindmap/agent/undo?id=" + mid)[1]["available"])
        self.assertFalse(self.req("GET", "/api/mindmap/agent/undo")[1]["available"])
        self.assertTrue(os.path.exists(os.path.join(self.temp.name, "mindmap_undo", mid + ".json")))
        self.assertFalse(os.path.exists(os.path.join(self.temp.name, "mindmap_agent_undo.json")))
        self.assertEqual(self.req("POST", "/api/mindmap/agent/undo", {})[0], 404, "main 没有可撤销的")
        self.assertIn(mm_agent._undo_path(mid), mm_agent.undo_paths(), "Agent 改编号时会一起迁移")
        status, out = self.req("POST", "/api/mindmap/agent/undo?id=" + mid, {})
        self.assertEqual(status, 200, out)
        self.assertNotIn("线上", [n["text"] for n in store.mindmap_load(mid)["nodes"]])
        self.assertEqual(store.mindmap_load(), main_before)

    def test_delete_map_cancels_its_tasks_and_clears_undo(self):
        mid = self.seed()
        mm_tasks.record({"request_id": RID, "base_revision": 1, "sent": [{"agent": self.a1, "name": "A"}], "map_id": mid})
        mm_tasks.record({"request_id": "d" * 32, "base_revision": 1, "sent": [{"agent": self.a1, "name": "A"}], "map_id": "main"})
        os.makedirs(os.path.join(self.temp.name, "mindmap_undo"), exist_ok=True)
        with open(mm_agent._undo_path(mid), "w") as f:
            f.write("{}")
        status, out = self.req("POST", "/api/mindmap/delete", {"id": mid})
        self.assertEqual((status, out["cancelled_tasks"]), (200, 1))
        self.assertTrue(mm_tasks.is_cancelled(RID))
        self.assertFalse(mm_tasks.is_cancelled("d" * 32), "别的导图的任务不动")
        self.assertFalse(os.path.exists(mm_agent._undo_path(mid)))
        # 导图已删：结果是 invalid + map_missing，不会应用到任何导图
        msgs = [{"id": 1, "from": "user", "text": "[MINDMAP_SUGGESTION:%s:%s:1]\nx\n本次上下文 JSON：\n%s" %
                 (RID, self.a1, json.dumps({"map_id": mid}))}]
        with patch.object(mm_agent, "chat_load", return_value=msgs):
            result = mm_agent.parse_proposal(self.a1, RID)
        self.assertEqual((result["status"], result["map_missing"]), ("invalid", True))

    def test_task_notice_names_the_map(self):
        mid = self.seed()
        mm_tasks.record({"request_id": RID, "base_revision": 1, "sent": [{"agent": self.a1, "name": "小助手"}], "map_id": mid})
        said = []
        with patch.object(mm_agent, "parse_proposal", return_value={"status": "ready"}):
            mm_tasks.tick(mm_agent, said.append)
        self.assertEqual(len(said), 1)
        self.assertIn("「第二张」", said[0])
        self.assertIn("的建议都回来了", said[0])

    def test_old_main_prompt_is_unchanged_and_maps_to_main(self):
        self.seed()
        sel = self.selection()
        sel.pop("focus")
        with patch.object(mm_agent, "chat_load", side_effect=AssertionError("unselected chat read")):
            preview = mm_agent.build_preview(sel)
        prompt = preview["previews"][0]["prompt"]
        self.assertNotIn("map_id", prompt)
        self.assertEqual(mm_agent.map_of_request({"text": prompt}), "main")
        self.assertEqual(mm_agent.map_of_request({"text": "x\n本次上下文 JSON：\n{\"map_id\": \"../x\"}"}), None)


# ---------------------------------------------------------------------------------------------- 能力
class CapabilityTest(Base):
    def setUp(self):
        super().setUp()
        p = patch.object(ext_module, "_packs_state", return_value={"mindmap": True})
        p.start()
        ext_module._enabled_cache["map"] = None
        self.addCleanup(p.stop)
        self.addCleanup(ext_module._enabled_cache.__setitem__, "map", None)

    def test_list_read_and_create_with_grant(self):
        store.mindmap_save(make_map("main 导图", [node(A, "根")]))
        mid, _ = store.mindmap_create("第二张")
        code, out = caps.call("core", "mindmap.list", {})
        self.assertEqual(code, 200)
        self.assertEqual({m["id"] for m in out["maps"]}, {"main", mid})
        code, out = caps.call("core", "mindmap.read", {"id": mid})
        self.assertEqual((code, out["title"], out["id"]), (200, "第二张", mid))
        self.assertEqual(caps.call("core", "mindmap.read", {"id": "mnothere"})[0], 404)
        self.assertEqual(caps.call("core", "mindmap.read", {"id": "../x"})[0], 404)
        cap = caps.get("mindmap.create")
        self.assertEqual((cap["mode"], cap["risk"]), ("write", "normal"))
        self.assertTrue(cap["meta"]["rule_action"])
        self.assertNotIn("agent_grant", cap["meta"])
        self.assertTrue(cap["undo"])                                     # 能撤销（移到「最近删除」）
        self.assertIn("能撤销，直接建；建之前先跟用户确认要建什么", cap["desc"])
        # 2026-12-02 二期：原「默认没授权 403」→ 不用授权；总开关关着时进待确认、一张都不建
        from wbcore import agent_confirm
        agent_confirm.set_direct(False)
        try:
            code, out = caps.call("agent:" + self.a1, "mindmap.create", {"title": "Agent 建的"})
            self.assertEqual(code, 202, out)
            agent_confirm.decide(out["confirm_id"], "deny")
        finally:
            agent_confirm.set_direct(True)
        code, out = caps.call("pack:files", "mindmap.create", {"title": "包建的"})
        self.assertEqual((code, out["error"]), (403, "cross_write"))
        self.assertEqual(len(store.mindmap_list()), 2, "关着总开关 / 别的包调都一张没建")
        code, out = caps.call("agent:" + self.a1, "mindmap.create",
                              {"title": "季度计划", "nodes": ["市场", "产品", " ", "渠道"]})
        self.assertEqual(code, 200, out)
        made = store.mindmap_load(out["id"])
        self.assertEqual([n["text"] for n in made["nodes"]], ["季度计划", "市场", "产品", "渠道"])
        self.assertEqual(len(made["edges"]), 3)
        self.assertEqual(out["url"], "/?mode=mindmap&map=" + out["id"])
        code, out = caps.call("agent:" + self.a1, "mindmap.create", {"title": "多行", "nodes": "甲\n乙\n\n丙"})
        self.assertEqual([n["text"] for n in store.mindmap_load(out["id"])["nodes"]], ["多行", "甲", "乙", "丙"])
        code, out = caps.call("agent:" + self.a1, "mindmap.create",
                              {"title": "很多节点", "nodes": ["节点%d" % i for i in range(60)]})
        self.assertEqual(code, 200)
        nodes = store.mindmap_load(out["id"])["nodes"]
        for i, a in enumerate(nodes):
            for b in nodes[i + 1:]:
                self.assertFalse(abs(a["x"] - b["x"]) < 220 and abs(a["y"] - b["y"]) < 72, "新建导图的节点不重叠")
        self.assertEqual(caps.call("agent:" + self.a1, "mindmap.create",
                                   {"title": "太多", "nodes": ["x"] * 61})[0], 400)
        self.assertEqual(caps.call("agent:" + self.a1, "mindmap.create", {"title": "  "})[0], 400)
        with patch.object(store, "MINDMAP_MAX_MAPS", len(store.mindmap_list())):
            code, out = caps.call("agent:" + self.a1, "mindmap.create", {"title": "超了"})
        self.assertEqual(code, 409)
        self.assertIn("上限", out["msg"])
        with open(os.path.join(caps.state_path("data", "plugin_calls.log")), encoding="utf-8") as f:
            self.assertIn("mindmap.create", f.read(), "调用记审计")


# ---------------------------------------------------------------------------------------------- 浏览器
@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 Playwright + /usr/bin/chromium")
class BrowserTest(HttpBase):
    shots = os.environ.get("MM_SHOTS_DIR", "")

    def shot(self, page, name):
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            page.screenshot(path=os.path.join(self.shots, name))

    def open(self, p, query="", **ctx):
        browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
        context = browser.new_context(**ctx)
        context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1" + query, wait_until="domcontentloaded")
        page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=10000)
        return browser, page, errors

    def flow(self, viewport, prefix, **ctx):
        store.mindmap_save(make_map("工作计划", [node(A, "工作计划的根")]))
        other, _ = store.mindmap_create("读书笔记")
        store.mindmap_save(make_map("读书笔记", [node(B, "第一章")]), other)
        os.utime(os.path.join(store.maps_dir(), "main.json"), (time.time() + 5, time.time() + 5))
        with sync_playwright() as p:
            browser, page, errors = self.open(p, viewport=viewport, **ctx)
            self.assertEqual(page.inner_text("#mmMapName"), "工作计划", "默认打开最近更新的一张")
            self.shot(page, prefix + "-1-open.png")
            # 切换
            page.click("#mmMapPick")
            page.wait_for_selector("#mmMapsMask.open .mm-map-row[data-id='%s']" % other)
            self.shot(page, prefix + "-2-list.png")
            box = page.locator("#mmMapsBox").bounding_box()
            self.assertLessEqual(box["x"] + box["width"], viewport["width"] + 1, "列表弹窗不超出屏幕")
            page.click(".mm-map-row[data-id='%s'] .mm-map-open" % other)
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '读书笔记'")
            page.wait_for_selector('.mm-node[data-id="%s"]' % B)
            self.assertIn("map=" + other, page.evaluate("location.search"))
            self.assertEqual(page.evaluate("localStorage.getItem('wbp_mindmap_last')"), other)
            # 有未保存修改时切换要提示：先让自动保存失败（断网），保证切换时确实有未保存的修改
            block = [True]
            page.route("**/api/mindmap/save*", lambda route: route.abort() if block[0] else route.continue_())
            page.fill("#mmTitle", "读书笔记（改）")
            page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'error'", timeout=5000)
            page.click("#mmMapPick")
            page.wait_for_selector("#mmMapsMask.open .mm-map-row[data-id='main']")
            page.click(".mm-map-row[data-id='main'] .mm-map-open")
            page.wait_for_selector("#mmAskMask.open")
            self.assertIn("还没保存的修改", page.inner_text("#mmAskMsg"))
            self.shot(page, prefix + "-3-unsaved.png")
            page.click("#mmAskCancel")          # 取消：留在原导图，修改还在
            page.wait_for_timeout(400)
            self.assertEqual(page.inner_text("#mmMapName"), "读书笔记（改）")
            self.assertEqual(store.mindmap_load(other)["title"], "读书笔记")
            block[0] = False
            self.assertEqual(page.locator("#mmMapsMask.open").count(), 1, "取消后导图列表还开着，可以接着选")
            page.click(".mm-map-row[data-id='main'] .mm-map-open")
            page.wait_for_selector("#mmAskMask.open")
            page.click("#mmAskOk")              # 保存并继续
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '工作计划'")
            page.unroute("**/api/mindmap/save*")
            self.assertEqual(store.mindmap_load(other)["title"], "读书笔记（改）", "切换前先保存")
            self.assertIn("工作计划的根", page.text_content(".mm-node[data-id='%s']" % A))
            # 新建
            page.click("#mmMapNew")
            page.wait_for_selector("#mmNameMask.open")
            page.fill("#mmNameInput", "新的想法")
            self.shot(page, prefix + "-4-new.png")
            page.click("#mmNameOk")
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '新的想法'")
            new_id = page.evaluate("new URL(location.href).searchParams.get('map')")
            self.assertEqual(store.mindmap_load(new_id)["title"], "新的想法")
            # 改名（当前导图）
            page.click("#mmMapPick")
            page.wait_for_selector("#mmMapsMask.open .mm-map-row[data-id='%s']" % new_id)
            page.click(".mm-map-row[data-id='%s'] [data-act='rename']" % new_id)
            page.wait_for_selector("#mmNameMask.open")
            page.fill("#mmNameInput", "改名后的想法")
            page.click("#mmNameOk")
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '改名后的想法'")
            self.assertEqual(page.input_value("#mmTitle"), "改名后的想法")
            self.assertEqual(store.mindmap_load(new_id)["title"], "改名后的想法")
            page.wait_for_selector("#mmNameMask.open", state="detached", timeout=3000)
            self.assertIn("改名后的想法", page.inner_text(".mm-map-row.current"), "列表里的名字跟着变")
            page.keyboard.press("Escape")       # 改名后留在列表里，Esc 关掉
            page.wait_for_selector("#mmMapsMask.open", state="detached", timeout=3000)
            # 在新导图上编辑，然后切回去再回来：内容各管各的
            page.click("#mmAdd")
            page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=8000)
            self.assertEqual(len(store.mindmap_load(new_id)["nodes"]), 1)
            self.assertEqual(len(store.mindmap_load()["nodes"]), 1)
            # 删除当前导图 → 进最近删除 → 恢复
            page.click("#mmMapPick")
            page.wait_for_selector("#mmMapsMask.open .mm-map-row[data-id='%s']" % new_id)
            page.click(".mm-map-row[data-id='%s'] [data-act='delete']" % new_id)
            page.wait_for_selector("#mmAskMask.open")
            self.assertIn("最近删除", page.inner_text("#mmAskMsg"))
            self.shot(page, prefix + "-5-delete.png")
            page.click("#mmAskOk")
            page.wait_for_function("document.querySelector('#mmMapName').textContent !== '改名后的想法'")
            with self.assertRaises(store.MindMapNotFound):
                store.mindmap_load(new_id)
            page.click("#mmChipTrash")
            page.wait_for_selector(".mm-map-trash")
            self.shot(page, prefix + "-6-trash.png")
            page.click(".mm-map-trash [data-act='restore']")
            page.wait_for_function("document.querySelector('#mmMapsStatus').textContent.indexOf('已恢复') >= 0")
            self.assertEqual(store.mindmap_load(new_id)["title"], "改名后的想法")
            page.keyboard.press("Escape")
            page.wait_for_selector("#mmMapsMask.open", state="detached", timeout=3000)
            # ?map= 打开指定导图
            page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1&map=" + other, wait_until="domcontentloaded")
            page.wait_for_function("document.querySelector('#mmMapName').textContent === '读书笔记（改）'", timeout=8000)
            # 不存在的 ?map= 退回最近的一张并提示
            page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1&map=mgone", wait_until="domcontentloaded")
            page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=8000)
            self.assertIn("不存在或已删除", page.inner_text("#mmNotice"))
            self.shot(page, prefix + "-7-final.png")
            self.assertEqual(errors, [])
            browser.close()

    def test_desktop_switch_create_rename_delete(self):
        self.flow({"width": 1360, "height": 900}, "desk")

    def test_mobile_390_switch_create_rename_delete(self):
        self.flow({"width": 390, "height": 844}, "m390", is_mobile=True, has_touch=True, device_scale_factor=2)

    def test_png_export_still_works_on_second_map(self):
        mid, _ = store.mindmap_create("导出用")
        store.mindmap_save(make_map("导出用", [node(A, "导出节点")]), mid)
        with sync_playwright() as p:
            browser, page, errors = self.open(p, query="&map=" + mid, viewport={"width": 1200, "height": 850},
                                              accept_downloads=True)
            page.wait_for_selector('.mm-node[data-id="%s"]' % A)
            with page.expect_download() as info:
                page.click("#mmExportPng")
            self.assertEqual(info.value.suggested_filename, "导出用.png")
            self.assertEqual(errors, [])
            browser.close()


class PackMarkerTest(unittest.TestCase):
    def test_migrated_instance_stays_enabled_after_restart(self):
        tmp = tempfile.mkdtemp(prefix="wb-marker-")
        try:
            with patch.object(ext_module, "STATE_DIR", tmp):
                self.assertFalse(ext_module._has_legacy_data("mindmap"))
                os.makedirs(os.path.join(tmp, "data", "mindmaps"))
                self.assertTrue(ext_module._has_legacy_data("mindmap"), "迁移后旧文件改名了，data/mindmaps 仍算旧数据")
        finally:
            shutil.rmtree(tmp, True)


if __name__ == "__main__":
    unittest.main()
