"""Agent 操作记录与撤销（wbcore/journal.py，2026-12-02，一期）。

python3 -m unittest -v tests.test_agent_actions
- 九个撤销钩子：notes.create / notes.save_version / files.save_version / clip.push / mindmap.create / mail.draft_save（新建、修改）/
  todos.create / todos.update / rules.propose，每个测：正常撤销、用户之后改过（409）、重复撤销（409）、对象不在了（410 / 404）。
- 记录：只记 agent: / rule: 的成功 write；轮转（500 条）、过期（7 天）、坏文件（.bad-* 备份后重建）、权限 0600、不记正文、
  记录失败不影响调用、并发撤销只成功一次。
- 接口：GET /api/agent-actions、POST /api/agent-actions/undo 的登录 / X-WB / 同源 / 大小 / Agent 令牌。
- 删除 / 清空（2026-12-02，DeleteClearTest）：单删（留底删掉、对象不动、广播）、不能撤的直接删、撤销记录折叠进原条目、清空、
  30 天自动清理（注入时间 journal._now）、安全（未登录 / X-WB / 跨站 / 1KB / Agent 令牌 / 参数）、删除和撤销并发。
- 浏览器（Playwright + /usr/bin/chromium，没有就跳过）：首页卡片和弹窗的桌面、手机 390 宽截图，写到 AA_SHOTS（默认 /tmp/agent-actions-shots）。
  删除 / 清空：桌面 1280、手机 390 × 浅色 / 深色（aa-del-*.png），可撤销的先弹确认、别的直接删、清空确认写条数；
  两个页面 A 清空后 B 的卡片和弹窗同步变空。
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import glob
import http.client
import json
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

_STATE = tempfile.mkdtemp(prefix="wb-agent-actions-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import chat as chat_mod, journal, todos, util as wbutil, homelayout, views_home, changes  # noqa: E402
from wbcore import mindmap as mm_store  # noqa: E402
from wbcore.plugins import capabilities as caps, packs as ext, rules  # noqa: E402
from packs.files import clip, core as fcore  # noqa: E402
from packs.notes import core as ncore  # noqa: E402
from packs.mail import drafts, pack as mail_pack, store as mstore  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

SHOTS = os.environ.get("AA_SHOTS", "/tmp/agent-actions-shots")
AID = chat_mod.CHAT_AGENTS[0][0]
AGENT = "agent:" + AID


def _start():
    app.AUTH["is_default"] = False
    token = "agent-actions-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


def _reset_journal():
    for p in glob.glob(os.path.join(_STATE, "data", "agent_actions*")):
        if os.path.isdir(p):
            shutil.rmtree(p, True)
        else:
            os.remove(p)
    journal._busy.clear()
    journal._orphan_at[0] = 0.0
    # 每个来源每天建待办 / 草稿 / 随手记各有 30 条上限：测试之间清掉
    for p in (todos.TODOS_FILE, os.path.join(mstore.root(), "drafts.json")):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    ncore._creates.clear()


def _setup_packs():
    for p in ("notes", "files", "mindmap", "mail"):
        ext.set_enabled(p, True)
    # 2026-12-02 二期：不用再授权「所有 Agent」，能撤销的写在总开关开着（默认）时直接执行
    from wbcore import agent_confirm
    assert agent_confirm.direct_on()
    if not mstore.accounts():
        mstore.put_account(mail_pack.normalize_account({"kind": "imap", "preset": "gmail", "user": "boss@gmail.com",
                                                        "name": "Gmail 工作"}, None, auth="oauth"))


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start()
        _setup_packs()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _reset_journal()

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        h = {}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        h.update(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read().decode("utf-8", "replace")
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    # ---- 小工具
    def call(self, name, args, caller=AGENT):
        code, out = caps.call(caller, name, args)
        self.assertEqual(code, 200, out)
        return out

    def last(self, cap=None):
        items = journal.listing(100)["items"]
        if cap:
            items = [x for x in items if x["cap"] == cap and not x.get("undo_of")]
        self.assertTrue(items, "应该有记录")
        return items[0]

    def undo(self, eid):
        st, d = self.req("POST", "/api/agent-actions/undo", {"id": eid})
        return st, d

    def ok_undo(self, eid):
        st, d = self.undo(eid)
        self.assertEqual(st, 200, d)
        self.assertTrue(d["ok"])
        self.assertEqual(d["item"]["status"], "undone")
        self.assertFalse(d["item"]["can_undo"])
        mine = [x for x in journal.listing(100, fold=False)["items"] if x.get("undo_of") == eid]
        self.assertEqual(len(mine), 1, "撤销本身也记一条")
        self.assertEqual(mine[0]["caller"], "user")
        self.assertFalse(mine[0]["can_undo"])
        return d

    def again(self, eid):
        st, d = self.undo(eid)
        self.assertEqual(st, 409, d)
        self.assertIn("撤销过", d["msg"])

    def fails(self, eid, code, word):
        st, d = self.undo(eid)
        self.assertEqual(st, code, d)
        self.assertFalse(d["ok"])
        self.assertIn(word, d["msg"])
        self.assertEqual(d["item"]["status"], "undo_failed")
        self.assertFalse(d["item"]["can_undo"], "4xx 失败后不能再点（原因写在 reason）")
        self.assertIn(word, d["item"]["reason"])
        return d


# ====================================================================== 九个钩子
class TodoHookTest(_Base):
    def make(self):
        return self.call("todos.create", {"title": "给华东客户回电话", "due_date": "2026-12-08"})["todo"]

    def test_create_undo(self):
        t = self.make()
        e = self.last("todos.create")
        self.assertTrue(e["can_undo"])
        self.assertEqual(e["ref"], {"type": "todo", "id": t["id"], "name": "给华东客户回电话", "url": "/?mode=home"})
        self.ok_undo(e["id"])
        self.assertFalse(any(r["id"] == t["id"] for r in todos.todos_load()))
        self.again(e["id"])

    def test_create_user_changed(self):
        t = self.make()
        e = self.last("todos.create")
        todos.todo_save({"id": t["id"], "title": "用户改过的", "due_date": "2026-12-08"})
        self.fails(e["id"], 409, "改过")
        self.assertTrue(any(r["id"] == t["id"] and r["title"] == "用户改过的" for r in todos.todos_load()), "不能删用户改过的")

    def test_create_gone(self):
        t = self.make()
        e = self.last("todos.create")
        todos.todo_delete(t["id"])
        self.fails(e["id"], 410, "不在")

    def test_reminder_sent_is_not_a_change(self):
        t = self.call("todos.create", {"title": "到点提醒", "reminder_at": "2020-01-01T09:00"})["todo"]
        e = self.last("todos.create")
        self.assertEqual(todos.dispatch_todo_reminders(lambda text, key: True), 1)   # 提醒发出去了不算用户改过
        self.ok_undo(e["id"])

    def test_update_undo(self):
        t = self.make()
        self.call("todos.update", {"id": t["id"], "title": "改成：周三回电话", "done": True, "priority": "high"})
        e = self.last("todos.update")
        self.assertEqual(e["summary"], "勾成完成待办「改成：周三回电话」")
        self.ok_undo(e["id"])
        row = next(r for r in todos.todos_load() if r["id"] == t["id"])
        self.assertEqual((row["title"], row["done"], row["priority"], row["due_date"]),
                         ("给华东客户回电话", False, "normal", "2026-12-08"))
        self.again(e["id"])
        # 留底撤销成功后删掉
        self.assertEqual(os.listdir(journal._snap_dir()), [])

    def test_update_user_changed(self):
        t = self.make()
        self.call("todos.update", {"id": t["id"], "title": "Agent 改的"})
        e = self.last("todos.update")
        todos.todo_set_done(t["id"], True)
        self.fails(e["id"], 409, "改过")
        row = next(r for r in todos.todos_load() if r["id"] == t["id"])
        self.assertEqual((row["title"], row["done"]), ("Agent 改的", True))

    def test_update_gone(self):
        t = self.make()
        self.call("todos.update", {"id": t["id"], "title": "Agent 改的"})
        e = self.last("todos.update")
        todos.todo_delete(t["id"])
        self.fails(e["id"], 410, "不在")

    def test_update_noop_not_undoable(self):
        t = self.make()
        self.call("todos.update", {"id": t["id"], "title": t["title"]})
        e = self.last("todos.update")
        self.assertFalse(e["can_undo"])
        self.assertIn("没有改动", e["reason"])

    def test_rule_caller_recorded(self):
        rid = "r-0000abcd"
        with caps.chain_scope({"rule": rid, "event": "x", "depth": 0}):
            out = self.call("todos.create", {"title": "联动建的"}, caller="rule:" + rid)
        e = self.last("todos.create")
        self.assertEqual(e["caller"], "rule:" + rid)
        self.assertEqual(e["caller_kind"], "rule")
        self.assertTrue(e["agent"].startswith("联动"))
        self.ok_undo(e["id"])
        self.assertFalse(any(r["id"] == out["todo"]["id"] for r in todos.todos_load()))


class RuleHookTest(_Base):
    RULE = {"name": "完成待办再建一条", "event": "todos.completed",
            "actions": [{"capability": "todos.create", "args": {"title": "跟进：{{payload.title}}"}}]}

    def setUp(self):
        super().setUp()
        for r in rules.all_rules():
            rules.delete(r["id"])

    def test_propose_undo(self):
        r = self.call("rules.propose", dict(self.RULE))["rule"]
        e = self.last("rules.propose")
        self.assertEqual(e["ref"]["url"], "/?mode=plugins&view=_rules")
        self.ok_undo(e["id"])
        self.assertIsNone(rules.get_rule(r["id"]))
        self.again(e["id"])

    def test_propose_enabled_or_changed(self):
        r = self.call("rules.propose", dict(self.RULE))["rule"]
        e = self.last("rules.propose")
        rules.set_enabled(r["id"], True)
        self.fails(e["id"], 409, "启用")
        self.assertIsNotNone(rules.get_rule(r["id"]))
        r2 = self.call("rules.propose", dict(self.RULE, name="第二条"))["rule"]
        e2 = self.last("rules.propose")
        rules.update(r2["id"], dict(self.RULE, name="用户改了名字", enabled=False), "user")
        self.fails(e2["id"], 409, "改过")

    def test_propose_gone(self):
        r = self.call("rules.propose", dict(self.RULE))["rule"]
        e = self.last("rules.propose")
        rules.delete(r["id"])
        self.fails(e["id"], 410, "不在")

    def test_replace_restores_old(self):
        r = self.call("rules.propose", dict(self.RULE))["rule"]
        self.call("rules.propose", dict(self.RULE, name="替换后的名字", replace=r["id"]))
        e = self.last("rules.propose")
        self.assertIn("改了提议", e["summary"])
        self.ok_undo(e["id"])
        self.assertEqual(rules.get_rule(r["id"])["name"], "完成待办再建一条")


class NotesHookTest(_Base):
    def test_create_undo(self):
        out = self.call("notes.create", {"title": "周报草稿", "body": "本周进展……这段正文不能进记录"})
        e = self.last("notes.create")
        self.assertEqual(e["ref"]["url"], "/?mode=notes&id=" + out["id"])
        self.ok_undo(e["id"])
        self.assertIsNone(ncore.get_item(out["id"]))
        self.again(e["id"])

    def test_create_user_changed(self):
        out = self.call("notes.create", {"title": "周报草稿", "body": "x"})
        e = self.last("notes.create")
        ncore.save({"id": out["id"], "cat": "article", "title": "我改过了", "body": "y"})
        self.fails(e["id"], 409, "改过")
        self.assertIsNotNone(ncore.get_item(out["id"]))

    def test_create_gone(self):
        out = self.call("notes.create", {"title": "周报草稿", "body": "x"})
        e = self.last("notes.create")
        ncore.delete(out["id"])
        self.fails(e["id"], 410, "不在")

    def _note_with_version(self):
        it = ncore.save({"cat": "idea", "title": "报价模板", "body": "原文"})
        out = self.call("notes.save_version", {"id": it["id"], "body": "Agent 的新版本"})
        return it, out

    def test_version_undo(self):
        it, out = self._note_with_version()
        e = self.last("notes.save_version")
        self.ok_undo(e["id"])
        cur = ncore.get_item(it["id"])
        self.assertEqual(cur["versions"], [])
        self.assertEqual(cur["body"], "原文", "原文不动")
        self.again(e["id"])

    def test_version_adopted(self):
        it, out = self._note_with_version()
        e = self.last("notes.save_version")
        ncore.adopt_version(it["id"], out["version"]["vid"], it["rev"])
        self.fails(e["id"], 409, "采用")
        self.assertEqual(ncore.get_item(it["id"])["body"], "Agent 的新版本")

    def test_version_gone(self):
        it, out = self._note_with_version()
        e = self.last("notes.save_version")
        ncore.delete_version(it["id"], out["version"]["vid"])
        self.fails(e["id"], 410, "删掉")
        it2, _ = self._note_with_version()
        e2 = self.last("notes.save_version")
        ncore.delete(it2["id"])
        self.fails(e2["id"], 410, "不在")


class FilesHookTest(_Base):
    def orig(self):
        return fcore.save_bytes(b"hello", "report.txt", "user", "", "", None)

    def test_version_undo(self):
        o = self.orig()
        out = self.call("files.save_version", {"id": o["id"], "text": "hello v2"})
        e = self.last("files.save_version")
        self.ok_undo(e["id"])
        self.assertIsNone(fcore.get(out["file"]["id"]))
        self.assertIsNotNone(fcore.get(o["id"]), "原件不动")
        self.again(e["id"])

    def test_version_pinned(self):
        o = self.orig()
        out = self.call("files.save_version", {"id": o["id"], "text": "hello v2"})
        e = self.last("files.save_version")
        fcore.set_pinned(out["file"]["id"], True)
        self.fails(e["id"], 409, "固定")
        self.assertIsNotNone(fcore.get(out["file"]["id"]))

    def test_version_gone(self):
        o = self.orig()
        out = self.call("files.save_version", {"id": o["id"], "text": "hello v2"})
        e = self.last("files.save_version")
        fcore.delete(out["file"]["id"])
        self.fails(e["id"], 410, "不在")

    def test_clip_undo(self):
        out = self.call("clip.push", {"text": "报价 7820（剪贴板正文）"})
        e = self.last("clip.push")
        self.assertEqual(e["ref"]["name"], "一段文字（%d 字）" % len("报价 7820（剪贴板正文）"))
        self.ok_undo(e["id"])
        self.assertIsNone(clip.get(out["item"]["id"]))
        self.again(e["id"])

    def test_clip_pinned(self):
        out = self.call("clip.push", {"text": "留着"})
        e = self.last("clip.push")
        clip.set_pinned(out["item"]["id"], True)
        self.fails(e["id"], 409, "置顶")

    def test_clip_gone(self):
        out = self.call("clip.push", {"text": "删了"})
        e = self.last("clip.push")
        clip.delete(out["item"]["id"])
        self.fails(e["id"], 410, "不在")


class MindmapHookTest(_Base):
    def test_create_undo(self):
        out = self.call("mindmap.create", {"title": "客户拜访计划", "nodes": ["华东", "华南"]})
        e = self.last("mindmap.create")
        d = self.ok_undo(e["id"])
        self.assertIn("最近删除", d["msg"])
        self.assertFalse(mm_store.mindmap_exists(out["id"]))
        self.assertTrue(any(r["id"] == out["id"] for r in mm_store.mindmap_trash_list()), "进了「最近删除」，还能恢复")
        self.again(e["id"])

    def test_create_user_changed(self):
        out = self.call("mindmap.create", {"title": "客户拜访计划", "nodes": ["华东"]})
        e = self.last("mindmap.create")
        mm_store.mindmap_rename(out["id"], "我改了名字")
        self.fails(e["id"], 409, "改过")
        self.assertTrue(mm_store.mindmap_exists(out["id"]))

    def test_create_gone(self):
        out = self.call("mindmap.create", {"title": "客户拜访计划", "tree": {"text": "中心", "children": [{"text": "A"}]}})
        e = self.last("mindmap.create")
        mm_store.mindmap_delete(out["id"])
        self.fails(e["id"], 410, "不在")


class MailHookTest(_Base):
    def new(self, **kw):
        args = dict({"to": "lisi@example.com", "subject": "下周拜访安排", "text": "李四好，下周二上午……（正文）"}, **kw)
        return self.call("mail.draft_save", args)["draft"]

    def test_create_undo(self):
        d = self.new()
        e = self.last("mail.draft_save")
        self.assertEqual(e["ref"]["name"], "下周拜访安排")
        self.ok_undo(e["id"])
        self.assertIsNone(drafts.get(d["id"]))
        self.again(e["id"])

    def test_create_user_changed_or_sent(self):
        d = self.new()
        e = self.last("mail.draft_save")
        drafts.update(d["id"], {"subject": "用户改的主题"}, who="user")
        self.fails(e["id"], 409, "改过")
        d2 = self.new(subject="第二封")
        e2 = self.last("mail.draft_save")
        drafts.begin_send(d2["id"], d2["rev"])
        drafts.finish_send(d2["id"], True)
        self.fails(e2["id"], 409, "发出去")

    def test_create_gone(self):
        d = self.new()
        e = self.last("mail.draft_save")
        drafts.delete(d["id"])
        self.fails(e["id"], 410, "不在")

    def test_update_undo(self):
        d = self.new()
        self.call("mail.draft_save", {"id": d["id"], "subject": "改过的主题", "text": "Agent 改的正文"})
        e = self.last("mail.draft_save")
        self.assertIn("改了草稿", e["summary"])
        self.ok_undo(e["id"])
        cur = drafts.get(d["id"])
        self.assertEqual((cur["subject"], cur["text"]), ("下周拜访安排", "李四好，下周二上午……（正文）"))
        self.assertGreater(cur["rev"], 2, "恢复也让版本号 +1（已拿到的发送确认码作废）")
        self.again(e["id"])

    def test_update_user_changed(self):
        d = self.new()
        self.call("mail.draft_save", {"id": d["id"], "subject": "Agent 改的"})
        e = self.last("mail.draft_save")
        drafts.update(d["id"], {"text": "用户又改了"}, who="user")
        self.fails(e["id"], 409, "改过")
        self.assertEqual(drafts.get(d["id"])["text"], "用户又改了")

    def test_update_gone(self):
        d = self.new()
        self.call("mail.draft_save", {"id": d["id"], "subject": "Agent 改的"})
        e = self.last("mail.draft_save")
        drafts.delete(d["id"])
        self.fails(e["id"], 410, "不在")


# ====================================================================== 记录本身
class JournalTest(_Base):
    def test_only_agent_rule_write_success(self):
        caps.call("user", "notes.create", {"title": "用户建的", "body": "x"})
        caps.call("core", "notes.create", {"title": "内核建的", "body": "x"})
        caps.call(AGENT, "todos.list", {})                                   # read 不记
        caps.call(AGENT, "todos.update", {"id": "0" * 32, "title": "x"})     # 失败（404）不记
        caps.call(AGENT, "todos.create", {"title": ""})                      # 参数不对不记
        self.assertEqual(journal.listing(100)["items"], [])
        self.call("todos.create", {"title": "Agent 建的"})
        self.assertEqual(len(journal.listing(100)["items"]), 1)

    def test_cap_without_undo_recorded_not_undoable(self):
        caps.register("demo.write", lambda a, c: {"ok": True}, "core", mode="write", label="演示")
        self.addCleanup(lambda: caps._CAPS.pop("demo.write", None))
        # 2026-12-02 二期：没有撤销钩子 = 撤销不了，Agent 调先进待确认，用户允许后执行，照样记一条「不能撤销」
        code, out = caps.call(AGENT, "demo.write", {})
        self.assertEqual(code, 202, out)
        self.assertEqual(journal.listing(100)["items"], [], "还没执行就不记")
        from wbcore import agent_confirm
        self.assertEqual(agent_confirm.decide(out["confirm_id"], "approve")[1]["status"], "done")
        e = self.last("demo.write")
        self.assertFalse(e["can_undo"])
        self.assertIn("不支持撤销", e["reason"])
        st, d = self.undo(e["id"])
        self.assertEqual(st, 409)
        # 登记了 undo 但 handler 没留撤销信息
        caps.register("demo.write2", lambda a, c: {"ok": True}, "core", mode="write", undo=lambda e, c: {"ok": True})
        self.addCleanup(lambda: caps._CAPS.pop("demo.write2", None))
        self.call("demo.write2", {})
        self.assertIn("没留撤销信息", self.last("demo.write2")["reason"])
        with self.assertRaises(ValueError):    # read 能力不能登记 undo
            caps.register("demo.read", lambda a, c: {}, "core", undo=lambda e, c: {})

    def test_no_body_no_secret_and_private_files(self):
        self.call("notes.create", {"title": "标题", "body": "绝密正文 SECRET-BODY-123"})
        self.call("clip.push", {"text": "剪贴板里的 SECRET-CLIP-456"})
        d = self.new_draft_and_update()
        with open(journal._file(), encoding="utf-8") as f:
            raw = f.read()
        for word in ("SECRET-BODY-123", "SECRET-CLIP-456", "SECRET-MAIL-789", "SECRET-MAIL-OLD"):
            self.assertNotIn(word, raw)
        st, out = self.req("GET", "/api/agent-actions")
        self.assertNotIn("SECRET-MAIL-OLD", json.dumps(out, ensure_ascii=False))
        self.assertNotIn("undo", out["items"][0], "撤销令牌不给前端")
        self.assertEqual(stat.S_IMODE(os.stat(journal._file()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(journal._snap_dir()).st_mode), 0o700)
        for p in os.listdir(journal._snap_dir()):
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(journal._snap_dir(), p)).st_mode), 0o600)
        self.assertTrue(d)

    def new_draft_and_update(self):
        d = self.call("mail.draft_save", {"to": "a@b.cn", "subject": "主题", "text": "SECRET-MAIL-OLD"})["draft"]
        self.call("mail.draft_save", {"id": d["id"], "text": "SECRET-MAIL-789"})
        return d

    def test_rotate_and_expire(self):
        with patch.object(journal, "MAX_ENTRIES", 5):
            for i in range(7):
                t = self.call("todos.create", {"title": "t%d" % i})["todo"]
            self.call("todos.update", {"id": t["id"], "title": "改过"})     # 第 8 条，带留底
            items = journal.listing(100)["items"]
            self.assertEqual(len(items), 5)
            self.assertEqual(items[0]["cap"], "todos.update")
            self.assertEqual(len(os.listdir(journal._snap_dir())), 1)
        # 过期：8 天前的只显示，不能撤；留底删掉
        with journal._Tx() as rows:
            for e in rows:
                e["at"] -= 8 * 86400
        items = journal.listing(100)["items"]
        keep_text = "%d 天" % journal.KEEP_DAYS
        self.assertTrue(all(not x["can_undo"] and keep_text in x["reason"] for x in items))
        self.assertTrue(all(x["status"] == "expired" for x in items))
        self.assertEqual(os.listdir(journal._snap_dir()), [])
        st, d = self.undo(items[0]["id"])
        self.assertEqual(st, 409)
        self.assertIn(keep_text, d["msg"])

    def test_bad_file_backed_up(self):
        self.call("todos.create", {"title": "第一条"})
        with open(journal._file(), "w", encoding="utf-8") as f:
            f.write("{坏了")
        self.assertEqual(journal.listing()["items"], [])
        bad = glob.glob(journal._file() + ".bad-*")
        self.assertEqual(len(bad), 1)
        with open(bad[0], encoding="utf-8") as f:
            self.assertEqual(f.read(), "{坏了")
        self.call("todos.create", {"title": "第二条"})
        self.assertEqual([x["summary"] for x in journal.listing()["items"]], ["新建待办「第二条」"])
        # 单条坏的：丢掉坏的、备份整份、只留好的
        with open(journal._file(), encoding="utf-8") as f:
            d = json.load(f)
        d["items"].append({"id": "bad", "at": "x"})
        with open(journal._file(), "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.assertEqual(len(journal.listing()["items"]), 1)
        self.assertEqual(len(glob.glob(journal._file() + ".bad-*")), 2)
        self.assertEqual(len(journal.listing()["items"]), 1)
        self.assertEqual(len(glob.glob(journal._file() + ".bad-*")), 2, "写回好的以后不再重复备份")

    def test_record_failure_does_not_break_call(self):
        with patch.object(journal, "_save", side_effect=OSError("disk full")):
            code, out = caps.call(AGENT, "todos.create", {"title": "记录写不上也要建好"})
        self.assertEqual(code, 200, out)
        self.assertTrue(any(r["title"] == "记录写不上也要建好" for r in todos.todos_load()))
        with patch.object(journal, "_record", side_effect=RuntimeError("boom")):
            code, out = caps.call(AGENT, "todos.create", {"title": "第二条"})
        self.assertEqual(code, 200, out)

    def test_concurrent_undo_once(self):
        self.call("todos.create", {"title": "并发撤销"})
        e = self.last("todos.create")
        orig = todos.todo_undo_create
        gate = threading.Event()

        def slow(rid, fp):
            gate.wait(2)
            return orig(rid, fp)
        res = []
        with patch.object(todos, "todo_undo_create", slow):
            ths = [threading.Thread(target=lambda: res.append(self.undo(e["id"])[0])) for _ in range(4)]
            for t in ths:
                t.start()
            time.sleep(0.5)
            gate.set()
            for t in ths:
                t.join(10)
        self.assertEqual(sorted(res), [200, 409, 409, 409])
        self.assertEqual(len([x for x in journal.listing(100, fold=False)["items"] if x.get("undo_of") == e["id"]]), 1)

    def test_hook_error_is_500_and_retryable(self):
        self.call("todos.create", {"title": "钩子出错"})
        e = self.last("todos.create")
        with patch.object(todos, "todo_undo_create", side_effect=RuntimeError("boom")):
            st, d = self.undo(e["id"])
        self.assertEqual(st, 500)
        self.assertTrue(d["item"]["can_undo"], "5xx 可以再点一次")
        self.ok_undo(e["id"])

    def test_undo_succeeds_when_journal_status_write_fails(self):
        todo = self.call("todos.create", {"title": "撤销写回失败仍恢复"})["todo"]
        e = self.last("todos.create")
        seq0 = changes.current()[1]
        with patch.object(journal, "_save", side_effect=OSError("disk full")):
            st, d = self.undo(e["id"])
        self.assertEqual(st, 200, d)
        self.assertTrue(d["ok"])
        self.assertIn("已撤销，但记录没写上", d["msg"])
        self.assertFalse(any(x["id"] == todo["id"] for x in todos.todos_load()), "对象已经恢复")
        types = [x["type"] for x in changes.since(seq0)[1]]
        self.assertEqual(types.count("todo"), 1)
        self.assertEqual(types.count("calendar"), 1)

    def test_provider_disabled(self):
        self.call("clip.push", {"text": "停用后"})
        e = self.last("clip.push")
        ext.set_enabled("files", False)
        try:
            item = self.last("clip.push")
            self.assertFalse(item["can_undo"])
            self.assertIn("停用", item["reason"])
            self.assertEqual(self.undo(e["id"])[0], 409)
        finally:
            ext.set_enabled("files", True)
        self.ok_undo(e["id"])


class ApiTest(_Base):
    def test_auth_xwb_origin_size_token(self):
        self.call("todos.create", {"title": "接口"})
        e = self.last()
        self.assertEqual(self.req("GET", "/api/agent-actions", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/agent-actions", xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": e["id"]}, auth=False)[0], 401)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": e["id"]}, xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": e["id"]},
                                  headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": e["id"]},
                                  headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", json.dumps({"id": e["id"], "x": "y" * 9000}).encode())[0], 413)
        tok = chat_mod.agent_tokens()[AID]
        bearer = {"Authorization": "Bearer " + tok}
        self.assertEqual(self.req("GET", "/api/agent-actions", auth=False, headers=bearer)[0], 401)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": e["id"]}, auth=False, headers=bearer)[0], 401)
        for path in ("/api/agent/agent-actions/undo", "/api/agent/actions/undo", "/api/agent/agent-actions"):
            self.assertEqual(self.req("POST", path, {"id": e["id"]}, auth=False, xwb=False, headers=bearer)[0], 404)
        self.assertEqual(self.last()["status"], "done", "被拒的请求都没撤")
        # 同源的 Origin 可以
        st, d = self.req("POST", "/api/agent-actions/undo", {"id": e["id"]},
                         headers={"Origin": "http://127.0.0.1:%d" % self.server.server_port, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200, d)

    def test_bad_args(self):
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": "nope"})[0], 400)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": "a-000000000000"})[0], 404)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", {"id": "a-000000000000", "extra": 1})[0], 400)
        self.assertEqual(self.req("POST", "/api/agent-actions/undo", b"[1]")[0], 400)
        self.assertEqual(self.req("GET", "/api/agent-actions?limit=abc")[0], 400)
        self.assertEqual(self.req("GET", "/api/agent-actions?before=../x")[0], 400)

    def test_list_paging_newest_first(self):
        for i in range(5):
            self.call("todos.create", {"title": "第%d条" % i})
        st, d = self.req("GET", "/api/agent-actions?limit=2")
        self.assertEqual(st, 200)
        self.assertEqual([x["summary"] for x in d["items"]], ["新建待办「第4条」", "新建待办「第3条」"])
        self.assertTrue(d["more"])
        st, d2 = self.req("GET", "/api/agent-actions?limit=2&before=" + d["next"])
        self.assertEqual([x["summary"] for x in d2["items"]], ["新建待办「第2条」", "新建待办「第1条」"])
        st, d3 = self.req("GET", "/api/agent-actions?limit=2&before=" + d2["next"])
        self.assertEqual(len(d3["items"]), 1)
        self.assertFalse(d3["more"])
        self.assertEqual(d3["next"], "")
        for x in d["items"]:
            self.assertEqual(set(x) >= {"id", "at", "caller", "agent", "cap", "provider", "ref", "summary", "status",
                                        "undone_at", "can_undo", "reason"}, True)

    def test_agent_http_call_recorded(self):
        tok = chat_mod.agent_tokens()[AID]
        st, d = self.req("POST", "/api/agent/plugins/call", {"capability": "todos.create", "params": {"title": "走 HTTP 建的"}},
                         auth=False, xwb=False, headers={"Authorization": "Bearer " + tok})
        self.assertEqual(st, 200, d)
        self.assertEqual(self.last()["summary"], "新建待办「走 HTTP 建的」")
        self.assertNotIn("_undo", json.dumps(d, ensure_ascii=False))


class HomeCardTest(_Base):
    def setUp(self):
        super().setUp()
        try:
            os.remove(homelayout.layout_file())
        except FileNotFoundError:
            pass

    def test_card_default_on_and_lazy(self):
        cat = homelayout.catalog()
        c = next(x for x in cat if x["id"] == "agent_actions")
        self.assertEqual((c["region"], c["kind"], c["default_on"]), ("grid", "core", True))
        st, body = self.req("GET", "/?mode=home&_wb_player_frame=1")
        self.assertEqual(st, 200)
        self.assertIn('data-card="agent_actions"', body)
        self.assertIn("/static/agent-actions.js?v=" + views_home.AA_VER, body)
        self.assertIn("/static/agent-actions.css?v=" + views_home.AA_VER, body)
        self.assertIn('id="aaModal"', body)
        st, d = self.req("GET", "/api/home/cards?ids=agent_actions")
        self.assertIn("这里暂时没有记录", d["cards"]["agent_actions"]["html"])
        for i in range(7):
            self.call("todos.create", {"title": "<b>第%d条</b>" % i})
        st, d = self.req("GET", "/api/home/cards?ids=agent_actions")
        html = d["cards"]["agent_actions"]["html"]
        self.assertEqual(html.count("<li>"), 5, "最多 5 条")
        self.assertNotIn("<b>", html)
        self.assertIn("&lt;b&gt;第6条", html)
        self.assertIn('href="/?aa=a-', html)
        self.assertIn("7 条可撤销", html)
        # 隐藏后不出页、也不给数据
        st, _ = self.req("POST", "/api/home/layout", {"visible": {"agent_actions": False}})
        self.assertEqual(st, 200)
        st, body = self.req("GET", "/?mode=home&_wb_player_frame=1")
        self.assertNotIn('data-card="agent_actions"', body)
        st, d = self.req("GET", "/api/home/cards?ids=agent_actions")
        self.assertNotIn("agent_actions", d["cards"])

    def test_static_files(self):
        self.assertEqual(views_home.AA_VER, "20261203aa7")
        for name in ("agent-actions.js", "agent-actions.css"):
            st, raw = self.req("GET", "/static/%s?v=%s" % (name, views_home.AA_VER), xwb=False)
            self.assertEqual(st, 200)
        with open(os.path.join(str(REPO_ROOT), "static", "agent-actions.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotRegex(js, r"=>|\blet\b|\bconst\b|`", "ES5")
        self.assertIn("it.late_status || it.status", js)


# ====================================================================== 删除 / 清空 / 折叠 / 30 天（2026-12-02）
class DeleteClearTest(_Base):
    """用户反馈：「Agent 最近做了什么」弹窗里的记录删不掉、清不空；一次撤销显示成两条。"""

    def undoable_update(self):
        t = self.call("todos.create", {"title": "要删记录的待办"})["todo"]
        self.call("todos.update", {"id": t["id"], "title": "改过的标题"})   # 带留底
        return t, self.last("todos.update")

    def snaps(self):
        try:
            return sorted(os.listdir(journal._snap_dir()))
        except FileNotFoundError:
            return []

    def test_delete_one_removes_snap_keeps_object(self):
        t, e = self.undoable_update()
        self.assertTrue(e["can_undo"])
        self.assertEqual(self.snaps(), [e["id"] + ".json"])
        seq0 = changes.current()[1]
        st, d = self.req("POST", "/api/agent-actions/delete", {"id": e["id"]})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["deleted"], 1)
        self.assertIn("不能再撤销", d["msg"])
        self.assertEqual(self.snaps(), [], "留底一起删")
        self.assertNotIn(e["id"], [x["id"] for x in journal.listing(100, fold=False)["items"]])
        self.assertEqual(len(journal.listing(100)["items"]), 1, "只删了这一条")
        cur = next(r for r in todos.todos_load() if r["id"] == t["id"])
        self.assertEqual(cur["title"], "改过的标题", "只删记录，不动对象本身")
        self.assertIn("agent_action", [r["type"] for r in changes.since(seq0)[1]], "广播 agent_action")
        self.assertEqual(self.req("POST", "/api/agent-actions/delete", {"id": e["id"]})[0], 404)
        self.assertEqual(self.undo(e["id"])[0], 404, "删了就撤销不了")

    def test_delete_not_undoable_and_expired(self):
        self.call("clip.push", {"text": "撤掉的"})
        e = self.last("clip.push")
        self.ok_undo(e["id"])
        self.call("todos.create", {"title": "过期的"})
        old = self.last("todos.create")
        with journal._Tx() as rows:
            next(x for x in rows if x["id"] == old["id"])["at"] -= 8 * 86400
        for eid in (e["id"], old["id"]):
            st, d = self.req("POST", "/api/agent-actions/delete", {"id": eid})
            self.assertEqual(st, 200, d)
            self.assertNotIn("不能再撤销", d["msg"])
        self.assertEqual(journal.listing(100, fold=False)["items"], [], "撤销记录跟着原条目一起删")

    def test_undo_record_folded(self):
        self.call("clip.push", {"text": "折叠"})
        e = self.last("clip.push")
        self.ok_undo(e["id"])
        st, d = self.req("GET", "/api/agent-actions")
        self.assertEqual(st, 200)
        self.assertEqual(len(d["items"]), 1, "「↩ 撤销：…」不单独一行")
        it = d["items"][0]
        self.assertEqual((it["id"], it["status"], it["status_text"]), (e["id"], "undone", "已撤销"))
        self.assertGreater(it["undone_at"], 0)
        self.assertEqual(it["undone_when"], "刚刚")
        self.assertFalse(any(x.get("undo_of") for x in d["items"]))
        self.assertEqual((d["total"], d["undoable"]), (1, 0))
        raw = journal.listing(100, fold=False)["items"]
        self.assertEqual(len(raw), 2, "数据层照旧保留 undo_of")
        self.assertEqual(raw[0]["undo_of"], e["id"])
        # 翻页按折叠后的算
        for i in range(3):
            self.call("todos.create", {"title": "页%d" % i})
        st, p1 = self.req("GET", "/api/agent-actions?limit=2")
        st, p2 = self.req("GET", "/api/agent-actions?limit=2&before=" + p1["next"])
        self.assertEqual([x["summary"] for x in p1["items"] + p2["items"]],
                         ["新建待办「页2」", "新建待办「页1」", "新建待办「页0」", e["summary"]])
        self.assertFalse(p2["more"])

    def test_clear(self):
        self.undoable_update()
        self.call("notes.create", {"title": "清空也不删正文", "body": "x"})
        self.call("clip.push", {"text": "撤掉的"})
        self.ok_undo(self.last("clip.push")["id"])
        n_todo = len(todos.todos_load())
        st, d = self.req("GET", "/api/agent-actions")
        self.assertEqual(d["total"], 4)
        self.assertEqual(d["undoable"], 3)
        self.assertTrue(self.snaps())
        st, d = self.req("POST", "/api/agent-actions/clear", {})
        self.assertEqual(st, 200, d)
        self.assertEqual((d["deleted"], d["undoable"]), (4, 3))
        self.assertEqual(journal.listing(100, fold=False)["items"], [])
        self.assertEqual(self.snaps(), [])
        self.assertEqual(len(todos.todos_load()), n_todo, "对象本身不动")
        st, d = self.req("GET", "/api/home/cards?ids=agent_actions")
        html = d["cards"]["agent_actions"]["html"]
        self.assertIn("这里暂时没有记录", html)
        self.assertNotIn("可撤销", html)
        st, d = self.req("POST", "/api/agent-actions/clear", {})
        self.assertEqual((st, d["deleted"]), (200, 0))
        self.assertIn("空", d["msg"])

    def test_prune_30_days(self):
        self.call("todos.create", {"title": "老的"})
        old = self.last()
        self.call("clip.push", {"text": "老的撤销了"})
        undone = self.last("clip.push")
        self.ok_undo(undone["id"])
        now = time.time()
        with journal._Tx() as rows:                     # 原条目 31 天前；它的撤销记录是刚刚的，也要跟着删
            for x in rows:
                if x["id"] in (old["id"], undone["id"]):
                    x["at"] = int(now - 31 * 86400)
        self.call("todos.create", {"title": "29 天的"})
        mid = self.last()
        with journal._Tx() as rows:
            next(x for x in rows if x["id"] == mid["id"])["at"] = int(now - 29 * 86400)
        self.call("todos.create", {"title": "新的"})
        items = journal.listing(100, fold=False)["items"]     # 读的时候就整理
        self.assertEqual([x["summary"] for x in items], ["新建待办「新的」", "新建待办「29 天的」"])
        self.assertEqual(items[1]["status"], "expired")
        # 注入时间：再过 2 天，29 天的那条也到 31 天了
        with patch.object(journal, "_now", lambda: now + 2 * 86400):
            self.assertEqual([x["summary"] for x in journal.listing(100)["items"]], ["新建待办「新的」"])
        with open(journal._file(), encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["items"]), 1, "删掉的写回文件")
        self.assertEqual(journal.MAX_ENTRIES, 500)
        self.assertEqual(journal.DROP_DAYS, 30)
        self.assertIn("30 天后自动清掉", views_home.AA_MODAL)

    def test_security(self):
        _, e = self.undoable_update()
        P = "/api/agent-actions/"
        for path, body in ((P + "delete", {"id": e["id"]}), (P + "clear", {})):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401)
            self.assertEqual(self.req("POST", path, body, xwb=False)[0], 403)
            self.assertEqual(self.req("POST", path, body, headers={"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(self.req("POST", path, body, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
            big = dict(body, pad="y" * 2000)
            self.assertEqual(self.req("POST", path, json.dumps(big).encode())[0], 413)
            tok = chat_mod.agent_tokens()[AID]
            bearer = {"Authorization": "Bearer " + tok}
            self.assertEqual(self.req("POST", path, body, auth=False, headers=bearer)[0], 401)
            self.assertEqual(self.req("POST", "/api/agent" + path[4:], body, auth=False, xwb=False, headers=bearer)[0], 404)
        self.assertEqual(self.req("POST", P + "delete", {"id": "../x"})[0], 400)
        self.assertEqual(self.req("POST", P + "delete", {"id": e["id"], "x": 1})[0], 400)
        self.assertEqual(self.req("POST", P + "delete", b"[1]")[0], 400)
        self.assertEqual(self.req("POST", P + "clear", {"all": True})[0], 400)
        self.assertEqual(len(journal.listing(100)["items"]), 2, "被拒的请求一条没删")
        self.assertEqual(len(self.snaps()), 1)
        st, d = self.req("POST", P + "delete", {"id": e["id"]},
                         headers={"Origin": "http://127.0.0.1:%d" % self.server.server_port, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200, d)

    def test_concurrent_delete_and_undo(self):
        """删除和撤销同时来：同一把锁 + 「正在撤销」标记，结果只有两种——撤销成功（删除 409，之后再删连撤销记录一起没），
        或者删除在前（撤销 404）。不会出现撤销做了、记录却丢了一半。"""
        self.call("todos.create", {"title": "并发删除"})
        e = self.last("todos.create")
        orig = todos.todo_undo_create
        gate, entered = threading.Event(), threading.Event()

        def slow(rid, fp):
            entered.set()
            gate.wait(5)
            return orig(rid, fp)
        res = {}
        with patch.object(todos, "todo_undo_create", slow):
            th = threading.Thread(target=lambda: res.setdefault("undo", self.undo(e["id"])))
            th.start()
            self.assertTrue(entered.wait(5))
            st, d = self.req("POST", "/api/agent-actions/delete", {"id": e["id"]})
            self.assertEqual(st, 409, d)
            self.assertIn("正在撤销", d["msg"])
            st, d = self.req("POST", "/api/agent-actions/clear", {})
            self.assertEqual(st, 409, d)
            gate.set()
            th.join(10)
        self.assertEqual(res["undo"][0], 200, res)
        self.assertEqual(len(journal.listing(100, fold=False)["items"]), 2)
        self.assertEqual(self.req("POST", "/api/agent-actions/delete", {"id": e["id"]})[0], 200)
        self.assertEqual(journal.listing(100, fold=False)["items"], [])
        # 反过来：先删、再撤 → 404，对象不动
        t = self.call("todos.create", {"title": "先删再撤"})["todo"]
        e2 = self.last("todos.create")
        self.assertEqual(self.req("POST", "/api/agent-actions/delete", {"id": e2["id"]})[0], 200)
        self.assertEqual(self.undo(e2["id"])[0], 404)
        self.assertTrue(any(r["id"] == t["id"] for r in todos.todos_load()))
        # 一起抢：8 个线程同时删 / 撤同一条，最后的状态自洽
        self.call("todos.create", {"title": "一起抢"})
        e3 = self.last("todos.create")
        out = []
        ths = [threading.Thread(target=lambda i=i: out.append(
            ("d", self.req("POST", "/api/agent-actions/delete", {"id": e3["id"]})[0]) if i % 2 else ("u", self.undo(e3["id"])[0])))
            for i in range(8)]
        for x in ths:
            x.start()
        for x in ths:
            x.join(15)
        dels = [c for k, c in out if k == "d" and c == 200]
        undos = [c for k, c in out if k == "u" and c == 200]
        self.assertLessEqual(len(dels), 1, out)
        self.assertLessEqual(len(undos), 1, out)
        rows = journal.listing(100, fold=False)["items"]
        if dels:
            self.assertEqual(rows, [], "删除成功后不留撤销记录")
        else:
            # 撤销先拿到锁时，其他并发删除可能都恰好在 _busy 期间返回 409；
            # 撤销完成后允许记录保留，随后再删，并确认原对象已撤回。
            self.assertEqual(undos, [200], out)
            self.assertTrue(any(r.get("id") == e3["id"] and r.get("status") == "undone" for r in rows), rows)
            self.assertEqual(self.req("POST", "/api/agent-actions/delete", {"id": e3["id"]})[0], 200)
            self.assertEqual(journal.listing(100, fold=False)["items"], [], "最后删除后没有落单的撤销记录")
        self.assertTrue(all(c in (200, 404, 409) for _, c in out), out)


# ====================================================================== 浏览器
@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BrowserTest(_Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.makedirs(SHOTS, exist_ok=True)
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()
        super().tearDownClass()

    def seed(self):
        try:
            os.remove(homelayout.layout_file())
        except FileNotFoundError:
            pass
        t = self.call("todos.create", {"title": "周三上午给华东区张三回电话，确认样品 A 下月的报价和交货时间"})["todo"]
        self.call("todos.update", {"id": t["id"], "priority": "high"})
        self.call("notes.create", {"title": "十一月销售周报（草稿）", "body": "x"})
        self.call("clip.push", {"text": "样品 A 7820"})
        self.call("mindmap.create", {"title": "2027 年客户拜访计划：华东、华南、西南三条线路", "nodes": ["华东", "华南"]})
        self.call("mail.draft_save", {"to": "lisi@example.com", "subject": "下周拜访安排确认", "text": "李四好"})
        # 一条已撤销的（显示「已撤销」）
        c = self.call("clip.push", {"text": "撤掉的"})
        self.ok_undo(self.last("clip.push")["id"])
        return c

    def page(self, w, h, mobile=False, theme="light"):
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s');localStorage.removeItem('wbp_more_closed');}catch(e){}" % theme)
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?mode=home" % self.server.server_port, wait_until="load")
        pg.wait_for_selector("#wbPlayerFrame")
        fr = None
        for _ in range(100):
            fr = next((f for f in pg.frames if f != pg.main_frame and "mode=home" in f.url), None)
            if fr:
                break
            pg.wait_for_timeout(100)
        fr.wait_for_selector('[data-card="agent_actions"]')
        self.addCleanup(ctx.close)
        self.errs = errs
        return pg, fr

    def check_box(self, fr, sel):
        """sel 里没有文字横向溢出，文字和背景对比度够（≥4.5，按钮 ≥3）。返回问题列表。"""
        return fr.evaluate(r"""(sel) => {
          function rgb(s){var m=/rgba?\(([^)]+)\)/.exec(s||'');if(!m)return null;var p=m[1].split(',').map(parseFloat);return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1};}
          function lum(c){function f(v){v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4);}return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b);}
          function bg(e){while(e){var c=rgb(getComputedStyle(e).backgroundColor);if(c&&c.a>0.5)return c;e=e.parentElement;}
            return document.documentElement.getAttribute('data-theme')==='dark'?{r:15,g:23,b:42,a:1}:{r:255,g:255,b:255,a:1};}
          var root=document.querySelector(sel), out=[], r=root.getBoundingClientRect();
          Array.prototype.forEach.call(root.querySelectorAll('*'),function(e){
            var x=e.getBoundingClientRect(); if(!x.width||!x.height) return;
            if(e.closest('.drag-handle')) return;   // 内核所有卡片共用的拖动把手（装饰，不是这张卡的内容）
            var st=getComputedStyle(e); if(st.visibility==='hidden'||st.display==='none') return;
            if(x.right>r.right+1||x.left<r.left-1) out.push('超出：'+e.className+' '+(e.textContent||'').slice(0,20));
            var own=Array.prototype.some.call(e.childNodes,function(n){return n.nodeType===3&&n.textContent.trim();});
            if(!own) return;
            if(e.scrollWidth>e.clientWidth+1&&st.textOverflow!=='ellipsis'&&st.overflow!=='visible') out.push('文字被截：'+e.className);
            var fg=rgb(st.color), b=bg(e); if(!fg) return;
            var L1=lum(fg),L2=lum(b),cr=(Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);
            var need=(e.tagName==='BUTTON'||parseFloat(st.fontSize)>=18)?3:4.5;
            if(cr<need) out.push('对比度 '+cr.toFixed(2)+'：'+e.className+' '+(e.textContent||'').slice(0,12));
          });
          return out;}""", sel)

    def _flow(self, w, h, mobile, tag):
        _reset_journal()
        self.seed()
        pg, fr = self.page(w, h, mobile)
        fr.evaluate("() => document.querySelector('[data-card=\"agent_actions\"]').scrollIntoView({block:'center'})")
        fr.wait_for_function("() => !document.querySelector('[data-card=\"agent_actions\"] [data-lz]')", timeout=15000)
        card = '[data-card="agent_actions"]'
        self.assertEqual(fr.locator(card + " .hc-list li").count(), 5)
        self.assertIn("已撤销", fr.inner_text(card))
        self.assertEqual(self.check_box(fr, card), [])
        self.assertTrue(fr.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"), "首页不横向溢出")
        pg.wait_for_timeout(200)
        fr.locator(card).screenshot(path=os.path.join(SHOTS, "aa-%s-card.png" % tag))
        # 点「全部」→ 3D 弹窗（不换页）
        url0 = fr.url
        fr.click(card + " .widget-h a.more")
        fr.wait_for_selector("#aaModal.open .aa-row")
        fr.wait_for_timeout(500)
        self.assertEqual(fr.url, url0, "不另开页面")
        box = fr.evaluate("() => { var r=document.querySelector('#aaModal .aa-box').getBoundingClientRect();"
                          " return [r.left, r.right, r.top, r.bottom, window.innerWidth, window.innerHeight]; }")
        self.assertGreaterEqual(box[0], -0.5)
        self.assertLessEqual(box[1], box[4] + 0.5, "弹窗不超出屏幕宽")
        self.assertLessEqual(box[3], box[5] + 0.5, "弹窗不超出屏幕高")
        self.assertEqual(self.check_box(fr, "#aaModal .aa-box"), [])
        self.assertGreaterEqual(fr.locator(".aa-undo").count(), 5)
        pg.screenshot(path=os.path.join(SHOTS, "aa-%s-dialog.png" % tag))
        # 撤销：二次确认 → toast → 这一条变「已撤销」
        row = fr.locator(".aa-row").filter(has=fr.locator(".aa-undo")).first
        rid = row.get_attribute("data-id")
        row.locator(".aa-undo").click()
        self.assertTrue(row.locator(".aa-confirm").is_visible())
        self.assertEqual(self.check_box(fr, '.aa-row[data-id="%s"]' % rid), [])
        pg.screenshot(path=os.path.join(SHOTS, "aa-%s-confirm.png" % tag))
        row.locator(".aa-no").click()
        self.assertFalse(row.locator(".aa-confirm").is_visible())
        self.assertEqual(next(x for x in journal.listing(100)["items"] if x["id"] == rid)["status"], "done", "取消不撤")
        row.locator(".aa-undo").click()
        row.locator(".aa-yes").click()
        fr.wait_for_function("(id) => { var r=document.querySelector('.aa-row[data-id=\"'+id+'\"]');"
                             " return r && r.querySelector('.aa-st-undone'); }", arg=rid, timeout=10000)
        toast = fr.inner_text("#wbcToast")
        self.assertTrue(toast.startswith("已") or "撤" in toast or "恢复" in toast, toast)
        self.assertEqual(next(x for x in journal.listing(100)["items"] if x["id"] == rid)["status"], "undone")
        pg.wait_for_timeout(300)
        pg.screenshot(path=os.path.join(SHOTS, "aa-%s-undone.png" % tag))
        fr.click("#aaDone")
        fr.wait_for_function("() => !document.getElementById('aaModal').classList.contains('open')")
        # 点卡片里的某一条也开弹窗，并定位到那一条
        fr.locator(card + " .hc-list a").first.click()
        fr.wait_for_selector("#aaModal.open .aa-row.aa-hit")
        pg.wait_for_timeout(500)
        pg.screenshot(path=os.path.join(SHOTS, "aa-%s-from-item.png" % tag))
        fr.locator("#aaDone").press("Escape")
        fr.wait_for_function("() => !document.getElementById('aaModal').classList.contains('open')")
        self.assertEqual(self.errs, [])

    def test_desktop(self):
        self._flow(1280, 860, False, "desktop")

    def test_mobile_390(self):
        self._flow(390, 844, True, "mobile")

    def test_undo_refreshes_calendar_and_cards(self):
        """2026-12-02 用户反馈：撤销了 Agent 建的待办，首页日历「当天待办」还在、点了说「不存在」。撤销后不刷新页面就要跟着变。"""
        _reset_journal()
        try:
            os.remove(homelayout.layout_file())
        except FileNotFoundError:
            pass
        pg, fr = self.page(1280, 860)
        day = fr.evaluate("() => window.WBCalendar && WBCalendar.getSelectedDate ? WBCalendar.getSelectedDate() : ''")
        self.assertRegex(day, r"^\d{4}-\d{2}-\d{2}$")
        title = "撤销后日历要跟着变的待办"
        self.call("todos.create", {"title": title, "due_date": day})
        pg.reload(wait_until="load")
        fr = None
        for _ in range(100):
            fr = next((f for f in pg.frames if f != pg.main_frame and "mode=home" in f.url), None)
            if fr:
                break
            pg.wait_for_timeout(100)
        fr.wait_for_function("(t) => (document.getElementById('calTodoList') || {}).textContent.indexOf(t) >= 0",
                             arg=title, timeout=10000)
        card = '[data-card="agent_actions"]'
        fr.evaluate("() => document.querySelector('[data-card=\"agent_actions\"]').scrollIntoView({block:'center'})")
        fr.wait_for_function("() => !document.querySelector('[data-card=\"agent_actions\"] [data-lz]')", timeout=15000)
        self.assertIn(title, fr.inner_text(card))
        fr.click(card + " .widget-h a.more")
        fr.wait_for_selector("#aaModal.open .aa-row .aa-undo")
        row = fr.locator(".aa-row").filter(has=fr.locator(".aa-undo")).first
        rid = row.get_attribute("data-id")
        row.locator(".aa-undo").click()
        row.locator(".aa-yes").click()
        fr.wait_for_function("(id) => { var r=document.querySelector('.aa-row[data-id=\"'+id+'\"]');"
                             " return r && r.querySelector('.aa-st-undone'); }", arg=rid, timeout=10000)
        # 日历当天待办、月历角标、首页卡片都不用刷新页面就变
        fr.wait_for_function("(t) => (document.getElementById('calTodoList') || {}).textContent.indexOf(t) < 0",
                             arg=title, timeout=10000)
        self.assertEqual(fr.locator("#calTable .cal-todo-mark").count(), 0)
        fr.wait_for_function("() => /已撤销/.test(document.querySelector('[data-card=\"agent_actions\"]').textContent)",
                             timeout=10000)
        self.assertEqual(self.errs, [])

    # ---- 删除 / 清空（2026-12-02）：桌面 1280、手机 390 × 浅色 / 深色截图，查溢出和对比度
    def frame_of(self, pg):
        for _ in range(100):
            fr = next((f for f in pg.frames if f != pg.main_frame and "mode=home" in f.url), None)
            if fr:
                return fr
            pg.wait_for_timeout(100)
        self.fail("首页 frame 没出来")

    def open_all(self, fr):
        card = '[data-card="agent_actions"]'
        fr.evaluate("() => document.querySelector('[data-card=\"agent_actions\"]').scrollIntoView({block:'center'})")
        fr.wait_for_function("() => !document.querySelector('[data-card=\"agent_actions\"] [data-lz]')", timeout=15000)
        fr.click(card + " .widget-h a.more")
        fr.wait_for_selector("#aaModal.open .aa-row")
        fr.wait_for_timeout(500)

    def in_view(self, fr, sel):
        b = fr.evaluate("(s) => { var r=document.querySelector(s).getBoundingClientRect();"
                        " return [r.left, r.right, r.top, r.bottom, window.innerWidth, window.innerHeight]; }", sel)
        self.assertGreaterEqual(b[0], -0.5, sel)
        self.assertLessEqual(b[1], b[4] + 0.5, sel + " 不超出屏幕宽")
        self.assertLessEqual(b[3], b[5] + 0.5, sel + " 不超出屏幕高")

    def _del_flow(self, w, h, mobile, theme):
        tag = "%s-%s" % ("mobile" if mobile else "desktop", theme)
        _reset_journal()
        self.seed()
        pg, fr = self.page(w, h, mobile, theme)
        self.assertEqual(fr.evaluate("() => document.documentElement.getAttribute('data-theme') || 'light'"), theme)
        self.open_all(fr)
        # 撤销那条不单独一行：原条目「已撤销」+「撤销于 …」
        self.assertEqual(fr.locator(".aa-row.aa-sub").count(), 0)
        self.assertNotIn("↩", fr.inner_text("#aaList"))
        undone = fr.locator(".aa-row").filter(has=fr.locator(".aa-st-undone")).first
        self.assertIn("撤销于", undone.inner_text())
        n = fr.locator(".aa-row").count()
        self.assertEqual(fr.locator(".aa-del").count(), n, "每条一个删除按钮")
        for lab in fr.eval_on_selector_all(".aa-del", "els => els.map(e => e.getAttribute('aria-label'))"):
            self.assertTrue(lab.startswith("删除这条记录："), lab)
        self.assertEqual(self.check_box(fr, "#aaModal .aa-box"), [])
        self.in_view(fr, "#aaModal .aa-box")
        pg.screenshot(path=os.path.join(SHOTS, "aa-del-%s-list.png" % tag))
        # 已撤销的：直接删，不弹确认
        uid = undone.get_attribute("data-id")
        undone.locator(".aa-del").click()
        fr.wait_for_function("(id) => !document.querySelector('.aa-row[data-id=\"'+id+'\"]')", arg=uid, timeout=10000)
        self.assertFalse(fr.evaluate("() => !!document.querySelector('#aaCfm.open')"), "已撤销的不弹确认")
        self.assertFalse(any(x["id"] == uid or x.get("undo_of") == uid for x in journal.listing(100, fold=False)["items"]))
        pg.wait_for_timeout(2400)   # 等上一条 toast 消失，截图干净
        # 还能撤销的：先弹 3D 确认
        row = fr.locator(".aa-row").filter(has=fr.locator(".aa-undo")).first
        rid = row.get_attribute("data-id")
        row.locator(".aa-del").click()
        fr.wait_for_selector("#aaCfm.open")
        pg.wait_for_timeout(500)
        self.assertIn("就不能撤销了", fr.inner_text("#aaCfm"))
        self.assertEqual(fr.evaluate("() => document.getElementById('aaCfm').getAttribute('role')"), "alertdialog")
        self.assertEqual(self.check_box(fr, "#aaCfm .aa-cbox"), [])
        self.in_view(fr, "#aaCfm .aa-cbox")
        pg.screenshot(path=os.path.join(SHOTS, "aa-del-%s-confirm.png" % tag))
        fr.click("#aaCfmNo")
        fr.wait_for_function("() => !document.getElementById('aaCfm').classList.contains('open')")
        self.assertTrue(any(x["id"] == rid for x in journal.listing(100)["items"]), "取消不删")
        row.locator(".aa-del").click()
        fr.wait_for_selector("#aaCfm.open")
        fr.click("#aaCfmOk")
        fr.wait_for_function("(id) => !document.querySelector('.aa-row[data-id=\"'+id+'\"]')", arg=rid, timeout=10000)
        self.assertFalse(any(x["id"] == rid for x in journal.listing(100)["items"]))
        self.assertTrue(fr.evaluate("() => document.getElementById('aaModal').classList.contains('open')"), "列表弹窗还开着")
        pg.wait_for_timeout(2400)
        # 清空：确认里写几条还能撤销
        left = journal.listing(100)
        fr.click("#aaClear")
        fr.wait_for_selector("#aaCfm.open")
        pg.wait_for_timeout(500)
        txt = fr.inner_text("#aaCfm")
        self.assertIn("清空全部 %d 条记录" % left["total"], txt)
        self.assertIn("其中 %d 条还能撤销" % left["undoable"], txt)
        self.assertEqual(self.check_box(fr, "#aaCfm .aa-cbox"), [])
        self.in_view(fr, "#aaCfm .aa-cbox")
        pg.screenshot(path=os.path.join(SHOTS, "aa-del-%s-clear-confirm.png" % tag))
        fr.click("#aaCfmOk")
        fr.wait_for_selector("#aaList .aa-empty")
        self.assertIn("30 天后自动清掉", fr.inner_text("#aaList"))
        self.assertTrue(fr.evaluate("() => document.getElementById('aaClear').disabled"))
        self.assertEqual(journal.listing(100, fold=False)["items"], [])
        self.assertEqual(self.check_box(fr, "#aaModal .aa-box"), [])
        pg.screenshot(path=os.path.join(SHOTS, "aa-del-%s-cleared.png" % tag))
        fr.click("#aaDone")
        fr.wait_for_function("() => !document.getElementById('aaModal').classList.contains('open')")
        card = '[data-card="agent_actions"]'
        fr.wait_for_function("() => /这里暂时没有记录/.test(document.querySelector('[data-card=\"agent_actions\"]').textContent)",
                             timeout=10000)
        self.assertEqual(self.check_box(fr, card), [])
        fr.locator(card).screenshot(path=os.path.join(SHOTS, "aa-del-%s-empty-card.png" % tag))
        self.assertEqual(self.errs, [])

    def test_delete_desktop_light(self):
        self._del_flow(1280, 860, False, "light")

    def test_delete_desktop_dark(self):
        self._del_flow(1280, 860, False, "dark")

    def test_delete_mobile_light(self):
        self._del_flow(390, 844, True, "light")

    def test_delete_mobile_dark(self):
        self._del_flow(390, 844, True, "dark")

    def test_two_pages_clear_sync(self):
        """两个页面：A 清空后，B 的首页卡片和开着的弹窗不刷新也变空（实时广播 agent_action）。"""
        _reset_journal()
        self.seed()
        pa, fa = self.page(1280, 860)
        errs_a = self.errs
        pb, fb = self.page(1280, 860)
        card = '[data-card="agent_actions"]'
        self.open_all(fb)
        self.assertGreater(fb.locator("#aaList .aa-row").count(), 0)
        self.assertIn("可撤销", fb.inner_text(card))
        self.open_all(fa)
        fa.click("#aaClear")
        fa.wait_for_selector("#aaCfm.open")
        fa.click("#aaCfmOk")
        fa.wait_for_selector("#aaList .aa-empty")
        fb.wait_for_selector("#aaList .aa-empty", timeout=15000)
        fb.wait_for_function("() => /这里暂时没有记录/.test(document.querySelector('[data-card=\"agent_actions\"]').textContent)",
                             timeout=15000)
        self.assertEqual(fb.locator("#aaList .aa-row").count(), 0)
        self.assertNotIn("可撤销", fb.inner_text(card))
        pb.screenshot(path=os.path.join(SHOTS, "aa-sync-b-after-clear.png"))
        self.assertEqual(errs_a + self.errs, [])

    def test_edit_home_toggle(self):
        _reset_journal()
        pg, fr = self.page(1280, 860)
        fr.click("#hlEdit")
        fr.wait_for_selector('#hlModal.open .hl-row[data-id="agent_actions"]')
        sw = fr.locator('.hl-row[data-id="agent_actions"] .hl-sw')
        self.assertEqual(sw.get_attribute("aria-checked"), "true", "新装默认显示")
        sw.click()
        fr.wait_for_selector('.hl-row[data-id="agent_actions"] .hl-sw[aria-checked="false"]')
        st, d = self.req("GET", "/api/home/layout")
        self.assertFalse(next(c for c in d["cards"] if c["id"] == "agent_actions")["on"])
        self.req("POST", "/api/home/layout", {"reset": True})


if __name__ == "__main__":
    unittest.main()
