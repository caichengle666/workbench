"""Agent 编号可编辑与关联运行数据迁移回归测试。"""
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
import json
import os
import unittest
import copy as _copy

from tests.test_packs import Server


def put_json(root, rel, data):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return path


def get_json(root, rel):
    with open(os.path.join(root, rel), encoding="utf-8") as f:
        return json.load(f)


class AgentAdminRenameTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # agent_tasks.json 只由运行中的 AQ 写（改编号时 AQ 在自己的锁里迁移内存状态再保存），
        # 所以排队状态在服务启动前放好，而不是运行中直接改文件。
        cls.s = Server(files={"chat/agent_tasks.json": json.dumps({
            "muse": {"done_upto": 2, "task": None, "tries": {}},
            "muse|g-abcdef": {"done_upto": 0, "task": None, "tries": {}, "last": {"agent": "muse", "key": "muse|g-abcdef"}},
        })})

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_rename_preserves_agent_data_and_rejects_conflicts(self):
        with open(os.path.join(str(REPO_ROOT), "webui.py"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn('id="ed-id" value="\'+esc(a.id||\'\')+\'"', page)
        self.assertNotIn("编号不变，令牌和聊天记录都不受影响", page)

        _, token_response = self.s.json("/api/agent-admin/tokens")
        old_token = token_response["tokens"]["muse"]
        put_json(self.s.dir, "chat/history/muse.json", [
            {"id": 1, "from": "user", "text": "旧私聊"},
            {"id": 2, "from": "muse", "text": "保留的回复"},
        ])
        put_json(self.s.dir, "chat/history/g-abcdef.json", [
            {"id": 1, "from": "muse", "text": "群消息", "to": ["muse", "muse-2"]},
        ])
        put_json(self.s.dir, "chat/groups.json", [
            {"id": "g-abcdef", "name": "测试群", "members": ["muse", "muse-2"], "lead": "muse"},
        ])
        put_json(self.s.dir, "chat/seq/muse.json", {"max": 9})
        put_json(self.s.dir, "chat/read/muse.json", {"user": 4, "agent": 3})
        put_json(self.s.dir, "chat/typing/muse.json", {"typing": False, "ts": 123})
        put_json(self.s.dir, "chat/stream/muse.json", {"stream_id": "s1", "text": "进行中", "ts": 123})
        put_json(self.s.dir, "agent-bus/muse/status.json", {"last_seen": "2026-11-25T17:00:00+08:00"})
        put_json(self.s.dir, "chat/quota.json", {"muse": {"pct": 60}})
        put_json(self.s.dir, "data/plugin_drafts.json", {"draft": {"agent": "muse", "conv": "muse"}})
        put_json(self.s.dir, "data/plugin_confirms.json", {"confirm": {"agent": "muse", "conv": "muse"}})
        put_json(self.s.dir, "data/mindmap_agent_tasks.json", {
            "request": {"agents": [{"agent": "muse", "name": "muse", "applied": 0}]},
        })
        put_json(self.s.dir, "data/mindmap_agent_undo.json", {"agent": "muse", "request_id": "x"})
        with open(os.path.join(self.s.dir, "avatar-muse.png"), "wb") as f:
            f.write(b"PNG-muse")

        # 新编号若已有会话数据，拒绝改号且两边原数据都不动。
        put_json(self.s.dir, "chat/history/muse-3.json", [{"id": 99, "text": "不可覆盖"}])
        status, collision = self.s.json("/api/agent-admin/agent/save", {
            "old_id": "muse", "id": "muse-3", "name": "主助手", "initial": "主", "role": "主 Agent",
        })
        self.assertEqual(status, 400)
        self.assertTrue(os.path.exists(os.path.join(self.s.dir, "chat/history/muse.json")))
        self.assertEqual(get_json(self.s.dir, "chat/history/muse-3.json")[0]["text"], "不可覆盖")
        os.remove(os.path.join(self.s.dir, "chat/history/muse-3.json"))

        status, saved = self.s.json("/api/agent-admin/agent/save", {
            "old_id": "muse", "id": "muse-3", "name": "主助手", "initial": "主", "role": "主 Agent",
        })
        self.assertEqual(status, 200, saved)
        self.assertTrue(saved["ok"])

        _, agents_response = self.s.json("/api/chat/agents")
        ids = [a["id"] for a in agents_response["agents"]]
        self.assertIn("muse-3", ids)
        self.assertNotIn("muse", ids)
        _, token_response = self.s.json("/api/agent-admin/tokens")
        self.assertEqual(token_response["tokens"]["muse-3"], old_token)
        self.assertNotIn("muse", token_response["tokens"])

        self.assertFalse(os.path.exists(os.path.join(self.s.dir, "chat/history/muse.json")))
        self.assertEqual(get_json(self.s.dir, "chat/history/muse-3.json")[1]["from"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "chat/history/g-abcdef.json")[0]["from"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "chat/history/g-abcdef.json")[0]["to"], ["muse-3", "muse-2"])
        group = get_json(self.s.dir, "chat/groups.json")[0]
        self.assertEqual(group["members"], ["muse-3", "muse-2"])
        self.assertEqual(group["lead"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "chat/seq/muse-3.json"), {"max": 9})
        self.assertEqual(get_json(self.s.dir, "chat/read/muse-3.json"), {"user": 4, "agent": 3})
        self.assertEqual(get_json(self.s.dir, "chat/typing/muse-3.json"), {"typing": False, "ts": 123})
        self.assertEqual(get_json(self.s.dir, "chat/stream/muse-3.json"), {"stream_id": "s1", "text": "进行中", "ts": 123})
        self.assertFalse(os.path.exists(os.path.join(self.s.dir, "agent-bus/muse")))
        self.assertEqual(get_json(self.s.dir, "agent-bus/muse-3/status.json")["last_seen"], "2026-11-25T17:00:00+08:00")
        queue = get_json(self.s.dir, "chat/agent_tasks.json")
        self.assertIn("muse-3", queue)
        self.assertIn("muse-3|g-abcdef", queue)
        self.assertEqual(queue["muse-3|g-abcdef"]["last"], {"agent": "muse-3", "key": "muse-3|g-abcdef"})
        self.assertEqual(queue["muse-3"]["done_upto"], 2)
        self.assertNotIn("muse", queue)
        self.assertNotIn("muse|g-abcdef", queue)
        # 头像跟着改名（L3）：没设 WB_STATE_DIR 时状态目录就是代码目录
        self.assertFalse(os.path.exists(os.path.join(self.s.dir, "avatar-muse.png")))
        status, _hdr, body = self.s.req("GET", "/avatar-muse-3.png")
        self.assertEqual(status, 200)
        self.assertEqual(body, "PNG-muse")
        self.assertEqual(get_json(self.s.dir, "chat/quota.json")["muse-3"], {"pct": 60})
        self.assertEqual(get_json(self.s.dir, "data/plugin_drafts.json")["draft"]["conv"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "data/plugin_confirms.json")["confirm"]["agent"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "data/mindmap_agent_tasks.json")["request"]["agents"][0]["agent"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "data/mindmap_agent_undo.json")["agent"], "muse-3")
        self.assertEqual(get_json(self.s.dir, "workbench.json")["notify_agent"], "muse-3")

        status, duplicate = self.s.json("/api/agent-admin/agent/save", {
            "old_id": "muse-3", "id": "muse-2", "name": "主助手", "initial": "主", "role": "主 Agent",
        })
        self.assertEqual(status, 400)
        self.assertIn("编号", duplicate["msg"])
        status, invalid = self.s.json("/api/agent-admin/agent/save", {
            "old_id": "muse-3", "id": "Bad ID", "name": "主助手", "initial": "主", "role": "主 Agent",
        })
        self.assertEqual(status, 400)
        _, agents_response = self.s.json("/api/chat/agents")
        self.assertIn("muse-3", [a["id"] for a in agents_response["agents"]])


class AgentRenameRollbackTest(unittest.TestCase):
    """M1/M2：改编号中途失败要全部撤销、之后能重试；迁移期间持有聊天 flock 和 AQ 的锁。进程内跑，好 monkeypatch。"""

    @classmethod
    def setUpClass(cls):
        import fcntl  # noqa: F401
        import threading
        from http.server import ThreadingHTTPServer
        import app
        from wbcore import chat
        cls.app, cls.chat = app, chat
        cls._saved_agents = _copy.deepcopy(chat.CHAT_AGENTS)
        cls._saved_auth = _copy.deepcopy(app.AUTH)
        cls._saved_sessions = _copy.deepcopy(app._SESSIONS)
        cls._saved_queue = {name: _copy.deepcopy(getattr(app.AQ, name))
                            for name in ("st", "seen", "utyping", "recent_done", "events", "_dup_logged")}
        cls._state_backup = _tempfile.mkdtemp(prefix="wb-agent-admin-state-backup-")
        cls._state_snapshot = os.path.join(cls._state_backup, "state")
        _shutil.copytree(chat.STATE_DIR, cls._state_snapshot)
        app.AUTH["is_default"] = False
        cls.session = "agent-rename-rollback-session"
        app._SESSIONS[cls.session] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.chat.CHAT_AGENTS[:] = cls._saved_agents
        cls.app.AUTH.clear()
        cls.app.AUTH.update(cls._saved_auth)
        cls.app._SESSIONS.clear()
        cls.app._SESSIONS.update(cls._saved_sessions)
        with cls.app.AQ.cv:
            for name, value in cls._saved_queue.items():
                setattr(cls.app.AQ, name, value)
            cls.app.AQ.cv.notify_all()
        _shutil.rmtree(cls.chat.STATE_DIR, ignore_errors=True)
        _shutil.copytree(cls._state_snapshot, cls.chat.STATE_DIR)
        _shutil.rmtree(cls._state_backup, ignore_errors=True)

    def post(self, path, payload):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        c.request("POST", path, json.dumps(payload).encode("utf-8"),
                  {"Content-Type": "application/json", "X-WB": "1", "Cookie": "wb_sess=" + self.session})
        r = c.getresponse()
        out = json.loads(r.read().decode("utf-8"))
        c.close()
        return r.status, out

    def seed(self, aid):
        chat = self.chat
        put_json(chat.CHAT_DIR, "history/%s.json" % aid, [{"id": 1, "from": "user", "text": "hi"}, {"id": 2, "from": aid, "text": "yo"}])
        put_json(chat.CHAT_DIR, "read/%s.json" % aid, {"user": 2, "agent": 1})
        put_json(chat.BUS_DIR, "%s/status.json" % aid, {"last_seen": "x"})
        put_json(chat.CHAT_DIR, "groups.json", [{"id": "g-abc123", "name": "群", "members": [aid], "lead": aid}])
        with open(os.path.join(chat.STATE_DIR, "avatar-%s.png" % aid), "wb") as f:
            f.write(b"PNG")
        self.app.AQ.st.setdefault(aid, {"done_upto": 1, "task": None, "tries": {}})
        self.app.AQ._save()

    def snapshot(self):
        chat = self.chat
        out = {}
        for root in (chat.STATE_DIR,):
            for dp, dns, fns in os.walk(root):
                for fn in fns:
                    if fn.endswith(".lock"):
                        continue
                    p = os.path.join(dp, fn)
                    with open(p, "rb") as f:
                        out[os.path.relpath(p, root)] = f.read()
        return out

    def rename(self, old, new):
        return self.post("/api/agent-admin/agent/save", {"old_id": old, "id": new, "name": new, "initial": "N", "role": "r"})

    def assert_rolled_back(self, before, old, new):
        chat = self.chat
        after = self.snapshot()
        self.assertEqual(sorted(after), sorted(before), "回滚后文件集合应与改号前一致")
        for k in before:
            self.assertEqual(after[k], before[k], "回滚后 %s 内容应与改号前一致" % k)
        ids = [a[0] for a in chat.CHAT_AGENTS]
        self.assertIn(old, ids)
        self.assertNotIn(new, ids)
        self.assertIn(old, self.app.AQ.st)
        self.assertNotIn(new, self.app.AQ.st)
        self.assertIn(old, chat.agent_tokens())

    def test_failure_midway_rolls_back_everything_and_retry_succeeds(self):
        chat = self.chat
        self.seed("muse")
        old_token = chat.agent_tokens()["muse"]
        before = self.snapshot()
        real_write = chat._agent_json_write

        def broken_write(path, data):
            if path == chat.GROUPS_FILE:     # 已经挪完聊天/状态文件、改完历史之后才失败
                raise OSError(13, "Permission denied (test)")
            return real_write(path, data)

        chat._agent_json_write = broken_write
        try:
            status, out = self.rename("muse", "musex")
        finally:
            chat._agent_json_write = real_write
        self.assertEqual(status, 500, out)
        self.assertIn("撤销", out["msg"])
        self.assert_rolled_back(before, "muse", "musex")

        # 最后一步（保存名单）失败：令牌文件和前面所有数据也要撤销
        real_save = chat.agents_save

        def broken_save(lst):
            raise OSError(28, "No space left on device (test)")

        chat.agents_save = broken_save
        try:
            status, out = self.rename("muse", "musex")
        finally:
            chat.agents_save = real_save
        self.assertEqual(status, 500, out)
        self.assert_rolled_back(before, "muse", "musex")

        status, out = self.rename("muse", "musex")
        self.assertEqual(status, 200, out)
        self.assertEqual(out["tokens"]["musex"], old_token)
        self.assertNotIn("muse", out["tokens"])
        self.assertTrue(os.path.isfile(os.path.join(chat.CHAT_HISTORY_DIR, "musex.json")))
        self.assertFalse(os.path.exists(os.path.join(chat.CHAT_HISTORY_DIR, "muse.json")))
        self.assertEqual(get_json(chat.CHAT_DIR, "history/musex.json")[1]["from"], "musex")
        self.assertEqual(get_json(chat.CHAT_DIR, "groups.json")[0]["members"], ["musex"])
        self.assertTrue(os.path.isfile(os.path.join(chat.STATE_DIR, "avatar-musex.png")))
        self.assertFalse(os.path.exists(os.path.join(chat.STATE_DIR, "avatar-muse.png")))
        self.assertIn("musex", self.app.AQ.st)
        self.assertNotIn("muse", self.app.AQ.st)
        self.assertIn("musex", get_json(chat.CHAT_DIR, "agent_tasks.json"))
        self.assertIn("musex", [a[0] for a in chat.CHAT_AGENTS])

    def test_rename_waits_for_chat_flock_and_queue_lock(self):
        import fcntl
        import threading
        import time
        chat, AQ = self.chat, self.app.AQ
        self.seed("muse-2")
        results = []

        def run(old, new):
            results.append(self.rename(old, new))

        # 有人正拿着 chat_append 用的那把 flock：改编号要等它放开
        lock = chat._chat_lock()
        fcntl.flock(lock, fcntl.LOCK_EX)
        t = threading.Thread(target=run, args=("muse-2", "worker"))
        t.start()
        time.sleep(0.4)
        self.assertTrue(t.is_alive(), "改编号应等聊天 flock")
        self.assertTrue(os.path.isfile(os.path.join(chat.CHAT_HISTORY_DIR, "muse-2.json")))
        lock.close()
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(results[-1][0], 200, results[-1])

        # AQ 正在自己的锁里（派单/交结论）：改编号同样要等
        with AQ.cv:
            t = threading.Thread(target=run, args=("worker", "worker-b"))
            t.start()
            time.sleep(0.4)
            self.assertTrue(t.is_alive(), "改编号应等 AQ.cv")
            self.assertIn("worker", AQ.st)
        t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual(results[-1][0], 200, results[-1])
        self.assertIn("worker-b", AQ.st)
        # 改完以后照常能往新编号写聊天（锁都放开了，没有死锁）
        self.assertTrue(chat.chat_append("worker-b", "user", "still works"))


if __name__ == "__main__":
    unittest.main()
