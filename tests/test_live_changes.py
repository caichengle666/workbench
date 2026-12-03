"""实时更新：数据变更广播（wbcore/changes.py）+ 推送接口 + 前端 WBC.onData（2026-12-02）。

python3 -m unittest -v tests.test_live_changes
用户：「不只是待办，其他的联动也要这样」——不管数据是谁改的（Agent、联动规则、撤销、另一台设备 / 标签页、包的后台任务），
开着的页面不用刷新就跟着变。
- 内核：bump 并发、环形缓冲溢出后 reset、epoch（重启）、从不抛异常、POST 路径映射。
- 接口：GET /api/changes/stream（SSE）鉴权、Agent 令牌 401、补发（since / Last-Event-ID）、心跳、连接上限、退出登录断开；
  GET /api/changes 长轮询。
- 写入路径：每个数据域至少一条（浏览器 POST、能力注册表、操作记录 / 撤销、后台写入），origin / by 字段，失败 / 只读的不广播。
- 浏览器（Playwright + /usr/bin/chromium，没有就跳过）：两个浏览器上下文当两台设备——A 开着首页，Agent 建待办 / 导图 / 推剪贴板 /
  起草邮件，A 的日历、卡片不刷新就变；B 撤销后 A 跟着变；整个标签页只开一条连接；随手记编辑器有没保存的内容时只出提示条；
  本页自己改的不重复刷新。提示条桌面 1280 / 手机 390 截图（LIVE_SHOTS，默认 /tmp/live-changes-shots），查溢出和对比度。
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
import shutil
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

_STATE = tempfile.mkdtemp(prefix="wb-live-changes-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import changes, chat as chat_mod, handler as handler_mod, journal, todos, homelayout  # noqa: E402
from wbcore.plugins import capabilities as caps, packs as ext  # noqa: E402
from packs.files import core as fcore  # noqa: E402
from packs.notes import core as ncore  # noqa: E402
from packs.mail import pack as mail_pack, store as mstore  # noqa: E402
from packs.mail.sources import SyncResult  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

HAS_BROWSER = sync_playwright is not None and os.path.exists("/usr/bin/chromium")
SHOTS = os.environ.get("LIVE_SHOTS", "/tmp/live-changes-shots")
AID = chat_mod.CHAT_AGENTS[0][0]
AGENT = "agent:" + AID


def _start():
    app.AUTH["is_default"] = False
    token = "live-changes-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


def _setup_packs():
    for p in ("notes", "files", "mindmap", "mail"):
        ext.set_enabled(p, True)
    # 2026-12-02 二期：不用再授权「所有 Agent」，能撤销的写在总开关开着（默认）时直接执行
    from wbcore import agent_confirm
    assert agent_confirm.direct_on()
    if not mstore.accounts():
        mstore.put_account(mail_pack.normalize_account({"kind": "imap", "preset": "gmail", "user": "boss@gmail.com",
                                                        "name": "Gmail 工作"}, None, auth="oauth"))


def _reset_limits():
    for p in (todos.TODOS_FILE, os.path.join(mstore.root(), "drafts.json")):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    ncore._creates.clear()
    journal._busy.clear()


def _since(seq):
    reset, items, cur = changes.since(seq, changes.EPOCH)
    return items


def _types(seq):
    return [r["type"] for r in _since(seq)]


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
        _reset_limits()

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=40)
        h = {}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        h.update(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        out = r.read().decode("utf-8", "replace")
        conn.close()
        if raw:
            return r.status, out
        try:
            return r.status, json.loads(out)
        except ValueError:
            return r.status, out

    def call(self, name, args, caller=AGENT):
        code, out = caps.call(caller, name, args)
        self.assertEqual(code, 200, out)
        return out


# ====================================================================== SSE 小读者
class _SSE(object):
    """原始 socket 读 SSE：status、headers、事件（[(event, id, data)]）和注释行。"""

    def __init__(self, port, path, cookie=None, headers=None, timeout=10):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        h = "GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAccept: text/event-stream\r\n" % (path, port)
        if cookie:
            h += "Cookie: wb_sess=%s\r\n" % cookie
        for k, v in (headers or {}).items():
            h += "%s: %s\r\n" % (k, v)
        self.sock.sendall((h + "\r\n").encode("utf-8"))
        self.f = self.sock.makefile("rb")
        line = self.f.readline().decode()
        self.status = int(line.split()[1])
        self.headers = {}
        while True:
            line = self.f.readline().decode().rstrip("\r\n")
            if not line:
                break
            k, _, v = line.partition(":")
            self.headers[k.strip().lower()] = v.strip()
        self.comments = []

    def event(self, timeout=10):
        """下一个事件 -> (event, id, data dict)；连接被关 -> None。注释行（: ping）收进 self.comments。"""
        self.sock.settimeout(timeout)
        ev, eid, data = "message", None, []
        while True:
            line = self.f.readline()
            if not line:
                return None
            line = line.decode("utf-8").rstrip("\r\n")
            if not line:
                if data:
                    return ev, eid, json.loads("\n".join(data))
                ev, eid, data = "message", None, []
                continue
            if line.startswith(":"):
                self.comments.append(line)
                continue
            k, _, v = line.partition(":")
            v = v[1:] if v.startswith(" ") else v
            if k == "event":
                ev = v
            elif k == "id":
                eid = v
            elif k == "data":
                data.append(v)

    def body(self):
        try:
            return self.f.read().decode("utf-8", "replace")
        except Exception:
            return ""

    def close(self):
        for x in (self.f, self.sock):   # makefile 还开着时 sock.close() 不会真的关连接
            try:
                x.close()
            except Exception:
                pass


# ====================================================================== 内核
class ChangesUnitTest(unittest.TestCase):
    def test_bump_concurrent_unique_and_monotonic(self):
        ep, s0 = changes.current()
        got = []
        lock = threading.Lock()

        def work(k):
            mine = [changes.bump("todo", "t%d-%d" % (k, i), origin="tab%05d" % k) for i in range(150)]
            with lock:
                got.extend(mine)

        ts = [threading.Thread(target=work, args=(k,)) for k in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(len(got), 1200)
        self.assertEqual(len(set(got)), 1200, "seq 不重复")
        self.assertEqual(sorted(got), list(range(s0 + 1, s0 + 1201)), "seq 连续")
        buf = list(changes._buf)
        self.assertEqual(len(buf), changes.BUFFER_MAX)
        self.assertEqual([r["seq"] for r in buf], list(range(s0 + 1201 - changes.BUFFER_MAX, s0 + 1201)))

    def test_since_reset_and_epoch(self):
        ep, s0 = changes.current()
        changes.bump("note", "a")
        changes.bump("note", "b")
        reset, items, cur = changes.since(s0, ep)
        self.assertFalse(reset)
        self.assertEqual([r["id"] for r in items], ["a", "b"])
        self.assertEqual(changes.since(cur, ep), (False, [], cur))
        self.assertTrue(changes.since(cur + 5, ep)[0], "seq 比现在还大（重启后回退）→ reset")
        self.assertTrue(changes.since(s0, "deadbeef")[0], "epoch 不对 → reset")
        for i in range(changes.BUFFER_MAX + 10):   # 溢出缓冲区
            changes.bump("clip", str(i))
        self.assertTrue(changes.since(s0, ep)[0], "since 掉出缓冲区 → reset")
        cur2 = changes.current()[1]
        _, items, _ = changes.since(cur2 - 3, ep)
        self.assertEqual(len(items), 3)
        self.assertEqual(changes.since(None, ep), (False, [], cur2), "不带 since：从现在开始推，不补发")

    def test_bump_never_raises_and_cleans(self):
        ep, s0 = changes.current()
        self.assertGreater(changes.bump("BAD TYPE!!", "x" * 500, origin="<script>", by="a\nb" * 50), 0)
        r = _since(s0)[-1]
        self.assertEqual(r["type"], "other")
        self.assertEqual(len(r["id"]), 80)
        self.assertEqual(r["origin"], "")
        self.assertNotIn("\n", r["by"])
        self.assertLessEqual(len(r["by"]), 40)
        self.assertEqual(changes._clean_type("plugin:visit_log"), "plugin:visit_log")

        class Boom(object):
            def __str__(self):
                raise RuntimeError("x")
        self.assertEqual(changes.bump("todo", Boom()), 0, "出错返回 0，不抛")

    def test_parse_since(self):
        class H(dict):
            def get(self, k, d=None):
                return dict.get(self, k, d)
        self.assertEqual(changes.parse_since({"since": ["12"], "epoch": ["abc1"]}), (12, "abc1"))
        self.assertEqual(changes.parse_since({}, H({"Last-Event-ID": "abc1.34"})), (34, "abc1"))
        self.assertEqual(changes.parse_since({"since": ["-1"]}), (None, ""))
        self.assertEqual(changes.parse_since({"since": ["7"], "epoch": ["<x>"]}), (7, ""))
        self.assertEqual(changes.parse_since({}, H()), (None, ""))

    def test_post_types(self):
        T = changes.post_types
        self.assertEqual(T("/api/todos/save"), ("todo", "calendar"))
        self.assertEqual(T("/api/todos/confirm-analysis"), ("todo", "calendar"))
        self.assertEqual(T("/api/todos/analyze"), ())
        self.assertEqual(T("/api/work-records/save"), ("record", "calendar"))
        self.assertEqual(T("/api/notes/add"), ("memo",))
        self.assertEqual(T("/api/jot/save"), ("note",))
        self.assertEqual(T("/api/jot/render"), ())
        self.assertEqual(T("/api/agent/jot/create"), ("note",))
        self.assertEqual(T("/api/agent/files/version"), ("file",))
        self.assertEqual(T("/api/mindmap/save"), ("mindmap",))
        self.assertEqual(T("/api/mindmap/agent/preview"), ())
        self.assertEqual(T("/api/mindmap/gen/local/create"), ("mindmap",))
        self.assertEqual(T("/api/files/clip"), ("clip",))
        self.assertEqual(T("/api/files/clip/pin"), ("clip",))
        self.assertEqual(T("/api/files/delete"), ("file",))
        self.assertEqual(T("/api/files/upload/chunk"), (), "收完最后一块由快传包自己广播")
        self.assertEqual(T("/api/mail/draft/save"), ("mail_draft",))
        self.assertEqual(T("/api/mail/draft/prepare"), ())
        self.assertEqual(T("/api/mail/att/remove"), ("mail_draft",))
        self.assertEqual(T("/api/mail/read"), ("mail",))
        self.assertEqual(T("/api/mail/oauth/check"), ())
        self.assertEqual(T("/api/rules"), ("rule",))
        self.assertEqual(T("/api/rules/test"), ())
        self.assertEqual(T("/api/agent-actions/undo"), ("agent_action",))
        self.assertEqual(T("/api/home/layout"), ("home_layout",))
        self.assertEqual(T("/api/calendar/notify"), ("calendar",))
        self.assertEqual(T("/api/countdowns/save"), ("countdown",))
        self.assertEqual(T("/api/plugin-admin/enable"), ("plugin",))
        self.assertEqual(T("/api/plugins/visit_log/list"), (), "首页插件卡片用它读数据：在能力注册表里按 write 广播")
        self.assertEqual(T("/api/chat/send"), ())
        self.assertEqual(T("/api/player/state"), ())
        self.assertEqual(T("/api/push/subscribe"), ())
        self.assertEqual(T("/api/backup/create"), ())
        self.assertEqual(T("/api/whatever/new"), ("whatever",), "没登记的也广播，宁可多发")
        self.assertEqual(T("/login"), ())

    def test_change_types(self):
        self.assertEqual(changes.domain_types(("todo", "calendar", "record", "calendar")),
                         ("todo", "calendar", "record"))
        self.assertEqual(caps.change_types({"name": "todos.create", "provider": "core"}), ("todo", "calendar"))
        self.assertEqual(caps.change_types({"name": "x.y", "provider": "notes"}, "note"), ("note",))
        self.assertEqual(caps.change_types({"name": "mail.draft_save", "provider": "mail"}), ("mail_draft",))
        self.assertEqual(caps.change_types({"name": "visit_log.add", "provider": "plugin:visit_log"}, "visit"),
                         ("plugin:visit_log",), "用户插件一律 plugin:<id>")
        self.assertEqual(caps.change_types({"name": "weird.x", "provider": "weird-pack"}), ("weird_pack",))


# ====================================================================== 接口
class StreamApiTest(_Base):
    def sse(self, path="/api/changes/stream", cookie=True, headers=None):
        s = _SSE(self.server.server_port, path, self.token if cookie else None, headers)
        self.addCleanup(s.close)
        return s

    def _wake_legacy(self):
        with changes._legacy_slock:
            for row in changes._legacy_streams.values():
                row["kick"].set()
        handler_mod.CHAT_HUB.broadcast("wakeup", {})
        deadline = time.time() + 3
        while changes.legacy_stats()["streams"] and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(changes.legacy_stats()["streams"], 0, "已关闭的聊天 / Agent SSE 释放名额")

    def test_auth(self):
        s = self.sse(cookie=False)
        self.assertEqual(s.status, 401)
        tok = chat_mod.agent_tokens()[AID]
        s = self.sse(headers={"Authorization": "Bearer " + tok})
        self.assertEqual(s.status, 401, "Agent 令牌一律 401（哪怕带着 cookie）")
        s = self.sse(cookie=False, headers={"Authorization": "Bearer " + tok})
        self.assertEqual(s.status, 401)
        s = self.sse(headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(s.status, 403)
        st, d = self.req("GET", "/api/changes?wait=0", xwb=False)
        self.assertEqual(st, 403, "长轮询要 X-WB")
        st, d = self.req("GET", "/api/changes?wait=0", auth=False)
        self.assertEqual(st, 401)
        st, d = self.req("GET", "/api/changes?wait=0", headers={"Authorization": "Bearer " + tok})
        self.assertEqual(st, 401)
        self.assertNotIn("/api/agent/changes", json.dumps(self.req("GET", "/api/agent/changes", auth=False, xwb=False,
                                                                   headers={"Authorization": "Bearer " + tok})[1]))

    def test_stream_hello_push_and_headers(self):
        s = self.sse()
        self.assertEqual(s.status, 200)
        self.assertTrue(s.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(s.headers.get("x-accel-buffering"), "no")
        self.assertIn("no-cache", s.headers.get("cache-control", ""))
        ev, eid, hello = s.event()
        self.assertEqual(ev, "hello")
        self.assertEqual(hello["epoch"], changes.EPOCH)
        seq = changes.bump("todo", "abc", origin="tabAAAAAA", by="小周")
        ev, eid, d = s.event()
        self.assertEqual((ev, eid), ("message", "%s.%d" % (changes.EPOCH, seq)))
        self.assertEqual({k: d[k] for k in ("seq", "type", "id", "origin", "by")},
                         {"seq": seq, "type": "todo", "id": "abc", "origin": "tabAAAAAA", "by": "小周"})

    def test_replay_since_and_last_event_id(self):
        ep, s0 = changes.current()
        a = changes.bump("note", "n1")
        b = changes.bump("mindmap", "m1")
        s = self.sse("/api/changes/stream?since=%d&epoch=%s" % (s0, ep))
        s.event()   # hello
        self.assertEqual([s.event()[2]["seq"], s.event()[2]["seq"]], [a, b])
        s2 = self.sse(headers={"Last-Event-ID": "%s.%d" % (ep, a)})
        s2.event()
        self.assertEqual(s2.event()[2]["seq"], b, "EventSource 自己重连带 Last-Event-ID 也补发")

    def test_reset_when_too_old_or_restarted(self):
        ep, s0 = changes.current()
        for i in range(changes.BUFFER_MAX + 5):
            changes.bump("clip", str(i))
        s = self.sse("/api/changes/stream?since=%d&epoch=%s" % (s0, ep))
        s.event()
        d = s.event()[2]
        self.assertTrue(d["reset"])
        self.assertEqual(d["seq"], changes.current()[1])
        s2 = self.sse("/api/changes/stream?since=3&epoch=oldepoch1")
        s2.event()
        self.assertTrue(s2.event()[2]["reset"], "重启过（epoch 变了）")
        s3 = self.sse("/api/changes/stream?since=%d" % (changes.current()[1] + 100))
        s3.event()
        self.assertTrue(s3.event()[2]["reset"], "seq 回退")
        st, d = self.req("GET", "/api/changes?since=%d&epoch=%s&wait=0" % (s0, ep))
        self.assertEqual((st, d["reset"]), (200, True))

    def test_heartbeat(self):
        with patch.object(changes, "PING", 0.3), patch.object(changes, "TICK", 0.1):
            s = self.sse()
            s.event()
            s.sock.settimeout(5)
            line = s.f.readline().decode()
            while not line.strip():
                line = s.f.readline().decode()
            self.assertEqual(line.strip(), ": ping")

    def test_connection_limits(self):
        with patch.object(changes, "STREAM_MAX", 3), patch.object(changes, "STREAM_PER_SESSION", 2):
            a = self.sse()
            a.event()
            b = self.sse()
            b.event()
            c = self.sse()   # 同一会话第三条：挤掉最早的 a
            c.event()
            ev = a.event(timeout=8)
            self.assertEqual(ev[0], "kicked", "最早那条先收到 kicked")
            self.assertIsNone(a.event(timeout=3), "kicked 后服务器关闭连接")
            other = "live-other-session"
            app._SESSIONS[other] = 4_000_000_000
            self.addCleanup(app._SESSIONS.pop, other, None)
            d = _SSE(self.server.server_port, "/api/changes/stream", other)
            self.addCleanup(d.close)
            d.event()
            e = _SSE(self.server.server_port, "/api/changes/stream", other)
            self.addCleanup(e.close)
            self.assertEqual(e.status, 503, "总数满了：503，页面退避后再连 / 改长轮询")
            self.assertLessEqual(changes.stats()["live"], 3)
            b.close()
            c.close()
            d.close()
            for _ in range(80):
                if changes.stats()["streams"] == 0:
                    break
                changes.bump("other")   # 叫醒等待中的连接，让它们发现对方断了
                time.sleep(0.1)
            self.assertEqual(changes.stats()["streams"], 0, "断开的连接释放名额，不占线程")

    def test_legacy_chat_stream_cap_kicks_oldest(self):
        token = "live-legacy-chat-cap-%d" % time.time_ns()
        app._SESSIONS[token] = 4_000_000_000
        self.addCleanup(app._SESSIONS.pop, token, None)
        with patch.object(changes, "LEGACY_TICK", 0.05):
            streams = []
            for _ in range(5):
                s = _SSE(self.server.server_port, "/api/chat/stream", token)
                streams.append(s)
                self.addCleanup(s.close)
                self.assertEqual(s.status, 200)
                self.assertEqual(s.event(timeout=3)[0], "hello")
            kicked = streams[0].event(timeout=3)
            self.assertEqual(kicked[0], "kicked")
            self.assertIsNone(streams[0].event(timeout=3))
            for s in streams:
                s.close()
            self._wake_legacy()

    def test_legacy_agent_stream_cap_kicks_oldest(self):
        token = chat_mod.agent_tokens()[AID]
        headers = {"Authorization": "Bearer " + token}
        with patch.object(changes, "LEGACY_TICK", 0.05):
            streams = []
            for _ in range(5):
                s = _SSE(self.server.server_port, "/api/agent/stream", headers=headers)
                streams.append(s)
                self.addCleanup(s.close)
                self.assertEqual(s.status, 200)
                self.assertEqual(s.event(timeout=3)[0], "hello")
            kicked = streams[0].event(timeout=3)
            self.assertEqual(kicked[0], "kicked")
            self.assertIsNone(streams[0].event(timeout=3))
            for s in streams:
                s.close()
            self._wake_legacy()

    def test_legacy_sse_global_limit_and_logout(self):
        token = "live-legacy-global-%d" % time.time_ns()
        app._SESSIONS[token] = 4_000_000_000
        self.addCleanup(app._SESSIONS.pop, token, None)
        with patch.object(changes, "LEGACY_STREAM_MAX", 1), patch.object(changes, "LEGACY_TICK", 0.05):
            first = _SSE(self.server.server_port, "/api/chat/stream", token)
            self.addCleanup(first.close)
            self.assertEqual(first.status, 200)
            self.assertEqual(first.event(timeout=3)[0], "hello")
            second = _SSE(self.server.server_port, "/api/agent/stream",
                          headers={"Authorization": "Bearer " + chat_mod.agent_tokens()[AID]})
            self.addCleanup(second.close)
            self.assertEqual(second.status, 503, "聊天和 Agent SSE 共用全站 32 条名额")
            first.close()
            second.close()
            self._wake_legacy()

        with patch.object(changes, "LEGACY_SESSION_RECHECK", 0.15), patch.object(changes, "LEGACY_TICK", 0.05):
            s = _SSE(self.server.server_port, "/api/chat/stream", token)
            self.addCleanup(s.close)
            self.assertEqual(s.status, 200)
            self.assertEqual(s.event(timeout=3)[0], "hello")
            app._SESSIONS.pop(token, None)
            self.assertIsNone(s.event(timeout=3), "退出登录后在复查周期内断开")
            self._wake_legacy()

    def test_legacy_agent_stream_rechecks_token_and_max_age(self):
        token = chat_mod.agent_tokens()[AID]
        with patch.object(changes, "LEGACY_SESSION_RECHECK", 0.15), patch.object(changes, "LEGACY_TICK", 0.05):
            s = _SSE(self.server.server_port, "/api/agent/stream",
                     headers={"Authorization": "Bearer " + token})
            self.addCleanup(s.close)
            self.assertEqual(s.status, 200)
            self.assertEqual(s.event(timeout=3)[0], "hello")
            with patch.object(handler_mod, "agent_tokens", return_value={AID: "rotated-token"}):
                self.assertIsNone(s.event(timeout=3), "Agent 令牌轮换后连接关闭")

        with patch.object(changes, "LEGACY_STREAM_MAX_AGE", 0.25), patch.object(changes, "LEGACY_TICK", 0.05):
            s = _SSE(self.server.server_port, "/api/chat/stream", self.token)
            self.addCleanup(s.close)
            self.assertEqual(s.status, 200)
            self.assertEqual(s.event(timeout=3)[0], "hello")
            self.assertIsNone(s.event(timeout=3), "SSE 到最长时长后主动断开")
        self.assertEqual(app.Handler.timeout, 60)

    def test_logout_and_max_age_close_stream(self):
        tok = "live-logout-session"
        app._SESSIONS[tok] = 4_000_000_000
        with patch.object(changes, "SESSION_RECHECK", 0.2), patch.object(changes, "TICK", 0.1):
            s = _SSE(self.server.server_port, "/api/changes/stream", tok)
            self.addCleanup(s.close)
            s.event()
            app._SESSIONS.pop(tok, None)
            self.assertIsNone(s.event(timeout=8), "退出登录后连接被关")
        with patch.object(changes, "STREAM_MAX_AGE", 0.5), patch.object(changes, "TICK", 0.1):
            s = self.sse()
            s.event()
            self.assertIsNone(s.event(timeout=8), "到最长时长服务器主动关，页面带 since 重连")

    def test_long_poll(self):
        ep, s0 = changes.current()
        threading.Timer(0.4, lambda: changes.bump("mail", "acc1")).start()
        t0 = time.time()
        st, d = self.req("GET", "/api/changes?since=%d&epoch=%s&wait=10" % (s0, ep))
        self.assertEqual(st, 200)
        self.assertLess(time.time() - t0, 5, "来了就返回，不等满")
        self.assertEqual([r["type"] for r in d["items"]], ["mail"])
        self.assertEqual(d["epoch"], ep)
        st, d = self.req("GET", "/api/changes?wait=0")
        self.assertEqual((d["items"], d["seq"]), ([], changes.current()[1]), "不带 since：只给现在的位置")
        with patch.object(changes, "POLL_MAX", 0):
            t0 = time.time()
            st, d = self.req("GET", "/api/changes?since=%d&epoch=%s&wait=20" % (changes.current()[1], ep))
            self.assertLess(time.time() - t0, 3, "长轮询满了：立即返回，不占线程")
            self.assertTrue(d.get("busy"), "长轮询满员明确告知客户端退避")

    def test_legacy_chat_header_failure_releases_slot_and_subscription(self):
        token = "live-legacy-header-fail-%d" % time.time_ns()
        app._SESSIONS[token] = 4_000_000_000
        self.addCleanup(app._SESSIONS.pop, token, None)
        base_streams = changes.legacy_stats()["streams"]
        with handler_mod.CHAT_HUB._lock:
            base_clients = len(handler_mod.CHAT_HUB._clients)
        original = handler_mod.Handler.end_headers

        def fail_chat_headers(handler):
            if handler.path == "/api/chat/stream":
                raise OSError("simulated response-header failure")
            return original(handler)

        with patch.object(handler_mod.Handler, "end_headers", fail_chat_headers):
            sock = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=3)
            sock.sendall(("GET /api/chat/stream HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: wb_sess=%s\r\n\r\n" % token).encode("ascii"))
            sock.settimeout(3)
            try:
                while sock.recv(4096):
                    pass
            finally:
                sock.close()
        deadline = time.time() + 3
        while changes.legacy_stats()["streams"] > base_streams and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(changes.legacy_stats()["streams"], base_streams, "响应头异常也释放 SSE 名额")
        with handler_mod.CHAT_HUB._lock:
            self.assertEqual(len(handler_mod.CHAT_HUB._clients), base_clients, "响应头异常也取消事件订阅")


# ====================================================================== 写入路径
class WritePathTest(_Base):
    TAB = "tabBBBBBB1"

    def post(self, path, body, origin=TAB, headers=None):
        h = {"X-WB-Client": origin, "Origin": "http://127.0.0.1:%d" % self.server.server_port}
        h.update(headers or {})
        return self.req("POST", path, body, headers=h)

    def mark(self):
        return changes.current()[1]

    def assertBumped(self, s0, typ, origin=None, id=None, by=None):
        rows = [r for r in _since(s0) if r["type"] == typ]
        self.assertTrue(rows, "应该广播 %s，实际 %s" % (typ, _types(s0)))
        if origin is not None:
            self.assertIn(origin, [r["origin"] for r in rows])
        if id is not None:
            self.assertIn(id, [r["id"] for r in rows])
        if by is not None:
            self.assertIn(by, [r["by"] for r in rows])
        return rows

    def test_todo_browser_and_failed_post(self):
        s0 = self.mark()
        st, d = self.post("/api/todos/save", {"title": "浏览器建的", "due_date": "2026-12-09"})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "todo", origin=self.TAB)
        self.assertBumped(s0, "calendar", origin=self.TAB)
        s1 = self.mark()
        st, d = self.post("/api/todos/save", {"title": ""})
        self.assertEqual(st, 400)
        self.assertEqual(_types(s1), [], "失败的写不广播")
        st, d = self.post("/api/todos/save", {"title": "x"}, origin="<bad>")
        self.assertEqual(st, 200)
        self.assertEqual(_since(s1)[-1]["origin"], "", "X-WB-Client 不合格当没有")

    def test_memo_countdown_layout_calendar_notify(self):
        s0 = self.mark()
        self.assertEqual(self.post("/api/notes/add", {"text": "便签一条"})[0], 200)
        self.assertBumped(s0, "memo", origin=self.TAB)
        s0 = self.mark()
        self.assertEqual(self.post("/api/countdowns/save", {"hidden": [], "items": [{"name": "交货", "date": "2026-12-30"}]})[0], 200)
        self.assertBumped(s0, "countdown")
        s0 = self.mark()
        st, d = self.post("/api/home/layout", {"visible": {"weather": False}})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "home_layout", origin=self.TAB)
        self.post("/api/home/layout", {"reset": True})
        s0 = self.mark()
        st, d = self.post("/api/calendar/notify", {"on": False, "time": "09:00"})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "calendar")

    def test_note_and_read_only_post(self):
        s0 = self.mark()
        st, d = self.post("/api/jot/save", {"cat": "idea", "title": "随手记一条", "body": "正文"})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "note", origin=self.TAB)
        s1 = self.mark()
        st, d = self.post("/api/jot/render", {"body": "**x**"})
        self.assertEqual(st, 200)
        self.assertEqual(_types(s1), [], "预览（读）不广播，免得两个页面互相触发")
        s1 = self.mark()
        self.call("notes.create", {"title": "Agent 写的", "body": "x"})
        self.assertBumped(s1, "note", by=chat_mod.agent_name(AID) if hasattr(chat_mod, "agent_name") else None)
        self.assertBumped(s1, "agent_action")

    def test_capability_read_does_not_bump(self):
        s0 = self.mark()
        self.call("todos.list", {})
        self.assertEqual(_types(s0), [])

    def test_mindmap_clip_file_draft_rule_by_agent(self):
        s0 = self.mark()
        m = self.call("mindmap.create", {"title": "实时更新导图", "nodes": ["甲", "乙"]})
        rows = self.assertBumped(s0, "mindmap", id=m.get("id") or m.get("map", {}).get("id"))
        self.assertTrue(all(r["origin"] == "" for r in rows), "Agent 改的没有 origin：所有页面都刷新")
        self.assertTrue(rows[0]["by"], "带上是谁改的（提示条用）")
        s0 = self.mark()
        self.call("clip.push", {"text": "样品 A 7820"})
        self.assertBumped(s0, "clip")
        s0 = self.mark()
        fcore.save_bytes(b"hello", "报价.txt", "user", "", "", None)
        self.assertBumped(s0, "file")
        s0 = self.mark()
        self.call("mail.draft_save", {"to": "lisi@example.com", "subject": "拜访确认", "text": "李四好"})
        self.assertBumped(s0, "mail_draft")
        s0 = self.mark()
        out = self.call("rules.propose", {"name": "实时更新测试规则", "event": "todos.completed",
                                          "actions": [{"capability": "todos.create", "args": {"title": "x"}}]})
        self.assertTrue(out.get("ok"), out)
        self.assertBumped(s0, "rule")
        self.assertBumped(s0, "agent_action")

    def test_agent_todo_broadcasts_each_domain_once(self):
        s0 = self.mark()
        self.call("todos.create", {"title": "只广播一次", "due_date": "2026-12-12"})
        types = _types(s0)
        self.assertEqual(types.count("todo"), 1)
        self.assertEqual(types.count("calendar"), 1)
        self.assertEqual(types.count("agent_action"), 1)

    def test_clip_browser_post(self):
        s0 = self.mark()
        st, d = self.post("/api/files/clip", {"text": "浏览器发的"})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "clip", origin=self.TAB)

    def test_undo_bumps_agent_action_and_object_with_origin(self):
        t = self.call("todos.create", {"title": "要撤销的", "due_date": "2026-12-10"})["todo"]
        e = [x for x in journal.listing(20)["items"] if x["cap"] == "todos.create"][0]
        s0 = self.mark()
        st, d = self.post("/api/agent-actions/undo", {"id": e["id"]})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "agent_action", origin=self.TAB)
        self.assertBumped(s0, "todo", origin=self.TAB, id=t["id"])
        self.assertBumped(s0, "calendar", origin=self.TAB)

    def test_mail_background_sync(self):
        aid = mstore.accounts()[0]["id"]
        s0 = self.mark()
        res = SyncResult(messages=[{"key": "k%d" % time.time_ns(), "date": int(time.time()), "from_name": "张三",
                                    "from_addr": "w@x.cn", "subject": "新邮件", "snippet": "x", "unread": True}],
                         state={"uidvalidity": 1})
        ids = mstore.apply_sync(aid, res, lambda: True)
        self.assertEqual(len(ids), 1)
        self.assertBumped(s0, "mail", id=aid, origin="")
        s1 = self.mark()
        mstore.apply_sync(aid, SyncResult(state={"uidvalidity": 1}), lambda: True)
        self.assertEqual(_types(s1), [], "什么都没变的同步不广播")

    def test_plugin_run_and_backup_restore_bump(self):
        from wbcore.plugins import host
        s0 = self.mark()
        with patch.dict(host._REG, {"demo_live": {"status": "on", "module": type("M", (), {"run": staticmethod(lambda ctx: None)}),
                                                  "manifest": {}}}), \
                patch.object(host, "_call_limited", lambda fn, args, t: fn(*args)), patch.object(host, "Ctx", lambda pid: None), \
                patch.object(host, "_lazy_start", lambda: None):
            ok, msg = host.run_now("demo_live")
        self.assertTrue(ok, msg)
        self.assertBumped(s0, "plugin:demo_live")

    def test_post_bumps_even_for_pack_routes_and_rule_runs(self):
        s0 = self.mark()
        st, d = self.post("/api/mail/read", {"ids": ["m" + "0" * 23], "read": True})
        self.assertEqual(st, 200, d)
        self.assertBumped(s0, "mail", origin=self.TAB)
        from wbcore.plugins import events
        s0 = self.mark()
        events._record({"rule": "r-x", "rule_name": "x", "event": "e", "event_id": "ev", "capability": "", "status": "ok"})
        self.assertBumped(s0, "rule_run", id="r-x")


# ====================================================================== 浏览器
@unittest.skipIf(not HAS_BROWSER, "没有 Playwright / Chromium")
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

    def setUp(self):
        super().setUp()
        try:
            os.remove(homelayout.layout_file())
        except FileNotFoundError:
            pass

    def page(self, mode="home", w=1280, h=860, mobile=False, theme="light"):
        """一个浏览器上下文 = 一台设备。返回 (page, 工作台 iframe, 出错列表)。"""
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1)
        tok = "live-ctx-%d-%d" % (os.getpid(), id(ctx))   # 每台「设备」自己的会话，好按会话数连接
        app._SESSIONS[tok] = 4_000_000_000
        self.addCleanup(app._SESSIONS.pop, tok, None)
        ctx.add_cookies([{"name": "wb_sess", "value": tok, "domain": "127.0.0.1", "path": "/"}])
        ctx.sess = tok
        ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s');localStorage.removeItem('wbp_more_closed');}catch(e){}" % theme)
        self.addCleanup(ctx.close)
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?mode=%s" % (self.server.server_port, mode), wait_until="load")
        fr = None
        for _ in range(150):
            fr = next((f for f in pg.frames if f != pg.main_frame and ("mode=" + mode) in f.url), None)
            if fr:
                break
            pg.wait_for_timeout(100)
        self.assertIsNotNone(fr)
        fr.wait_for_load_state("load")
        # 等这个页面向顶层登记、连接建立（hello 收到）
        pg.wait_for_function("() => window.WBC && WBC._live && WBC._live.clients.length > 0 && WBC._live.seq != null", timeout=15000)
        pg.sess = tok
        return pg, fr, errs

    def streams_of(self, pg):
        """这台「设备」（会话）现在开着几条推送连接。"""
        key = changes._sess_key(pg.sess)
        with changes._slock:
            return sum(1 for v in changes._streams.values() if v["sess"] == key and not v["kick"].is_set())

    def wait_text(self, fr, sel, text, gone=False, timeout=12000):
        fr.wait_for_function("([s, t, g]) => { var e = document.querySelector(s); if (!e) return false;"
                             " var has = e.textContent.indexOf(t) >= 0; return g ? !has : has; }",
                             arg=[sel, text, gone], timeout=timeout)

    def check_box(self, fr, sel):
        return fr.evaluate(r"""(sel) => {
          function rgb(s){var m=/rgba?\(([^)]+)\)/.exec(s||'');if(!m)return null;var p=m[1].split(',').map(parseFloat);return {r:p[0],g:p[1],b:p[2],a:p.length>3?p[3]:1};}
          function lum(c){function f(v){v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4);}return 0.2126*f(c.r)+0.7152*f(c.g)+0.0722*f(c.b);}
          function bg(e){while(e){var c=rgb(getComputedStyle(e).backgroundColor);if(c&&c.a>0.5)return c;e=e.parentElement;}return {r:255,g:255,b:255,a:1};}
          var root=document.querySelector(sel); if(!root) return ['没找到 '+sel];
          var out=[], r=root.getBoundingClientRect();
          if(r.right>window.innerWidth+1||r.left<-1) out.push('提示条超出屏幕');
          [root].concat(Array.prototype.slice.call(root.querySelectorAll('*'))).forEach(function(e){
            var x=e.getBoundingClientRect(); if(!x.width||!x.height) return;
            var st=getComputedStyle(e); if(st.visibility==='hidden'||st.display==='none') return;
            if(e!==root&&(x.right>r.right+1||x.left<r.left-1)) out.push('超出：'+e.className+' '+(e.textContent||'').slice(0,20));
            var own=Array.prototype.some.call(e.childNodes,function(n){return n.nodeType===3&&n.textContent.trim();});
            if(!own) return;
            if(e.scrollWidth>e.clientWidth+1&&st.overflow!=='visible') out.push('文字被截：'+e.className);
            var fg=rgb(st.color), b=bg(e); if(!fg) return;
            var L1=lum(fg),L2=lum(b),cr=(Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);
            if(cr<4.5) out.push('对比度 '+cr.toFixed(2)+'：'+e.className+' '+(e.textContent||'').slice(0,12));
          });
          return out;
        }""", sel)

    # ---------------------------------------------------------------- A 开着首页，Agent 动手 / B 撤销
    def test_two_devices_home_follows_agent_and_undo(self):
        pa, fa, errs_a = self.page("home")
        day = fa.evaluate("() => WBCalendar.getSelectedDate()")
        self.assertEqual(self.streams_of(pa), 1, "整个标签页只开一条连接（顶层外壳负责，iframe 不另开）")
        # 卡片先进视口加载出来
        for card in ("agent_actions", "pack:mindmap:recent", "pack:files:recent"):
            fa.evaluate("(c) => { var e = document.querySelector('[data-card=\"' + c + '\"]'); if (e) e.scrollIntoView({block:'center'}); }", card)
            fa.wait_for_function("(c) => { var e = document.querySelector('[data-card=\"' + c + '\"]'); return e && !e.querySelector('[data-lz]'); }",
                                 arg=card, timeout=15000)
        title = "Agent 实时建的待办"
        self.call("todos.create", {"title": title, "due_date": day})
        self.wait_text(fa, "#calTodoList", title)
        fa.wait_for_function("() => document.querySelectorAll('#calTable .cal-todo-mark').length > 0", timeout=10000)
        self.wait_text(fa, '[data-card="agent_actions"]', title)
        self.call("mindmap.create", {"title": "实时出现的导图", "nodes": ["一", "二"]})
        self.wait_text(fa, '[data-card="pack:mindmap:recent"]', "实时出现的导图")
        self.call("clip.push", {"text": "实时推来的剪贴板"})
        self.wait_text(fa, '[data-card="pack:files:recent"]', "实时推来的剪贴板")
        self.call("mail.draft_save", {"to": "lisi@example.com", "subject": "实时起草的邮件", "text": "李四好"})
        self.wait_text(fa, '[data-card="agent_actions"]', "实时起草的邮件")
        pa.screenshot(path=os.path.join(SHOTS, "live-a-home-after-agent.png"), full_page=False)

        # B 是另一台设备：打开首页弹窗，撤销 Agent 建的待办 → A 不刷新就变
        pb, fb, errs_b = self.page("home")
        self.assertEqual((self.streams_of(pa), self.streams_of(pb)), (1, 1))
        fb.evaluate("() => document.querySelector('[data-card=\"agent_actions\"]').scrollIntoView({block:'center'})")
        fb.wait_for_function("() => !document.querySelector('[data-card=\"agent_actions\"] [data-lz]')", timeout=15000)
        fb.click('[data-card="agent_actions"] .widget-h a.more')
        fb.wait_for_selector("#aaModal.open .aa-row .aa-undo")
        e = [x for x in journal.listing(50)["items"] if x["cap"] == "todos.create" and title in x["summary"]][0]
        row = fb.locator('.aa-row[data-id="%s"]' % e["id"])
        row.locator(".aa-undo").click()
        row.locator(".aa-yes").click()
        self.wait_text(fa, "#calTodoList", title, gone=True)
        self.assertEqual(fa.locator("#calTable .cal-todo-mark").count(), 0)
        fa.wait_for_function("() => /已撤销/.test(document.querySelector('[data-card=\"agent_actions\"]').textContent)", timeout=10000)
        self.assertEqual(errs_a + errs_b, [])

    # ---------------------------------------------------------------- 本页自己改的不重复刷新
    def test_own_change_not_refetched_but_others_are(self):
        pa, fa, errs = self.page("home")
        fa.evaluate("""() => { window.__todoGets = 0; var f = window.fetch;
          window.fetch = function (u, o) { if (typeof u === 'string' && u.indexOf('/api/todos?month=') === 0) window.__todoGets++; return f.apply(this, arguments); }; }""")
        day = fa.evaluate("() => WBCalendar.getSelectedDate()")
        # 本页发的写请求（自动带 X-WB-Client）：服务器照样广播，但本页收到后跳过
        r = fa.evaluate("(d) => WBC.post('/api/todos/save', {title: '本页自己建的', due_date: d})", day)
        self.assertTrue(r["ok"])
        pa.wait_for_timeout(2500)
        self.assertEqual(fa.evaluate("() => window.__todoGets"), 0, "自己改的不重复刷新")
        # 同一个请求换成别的标签页 id（= 另一台设备）：本页要重读
        st, d = self.req("POST", "/api/todos/save", {"title": "另一台设备建的", "due_date": day},
                         headers={"X-WB-Client": "otherdevice1"})
        self.assertEqual(st, 200, d)
        self.wait_text(fa, "#calTodoList", "另一台设备建的")
        self.assertGreaterEqual(fa.evaluate("() => window.__todoGets"), 1)
        self.assertEqual(errs, [])

    # ---------------------------------------------------------------- 随手记编辑器：未保存的内容绝不覆盖
    def _notes_editor_conflict(self, w, h, mobile, tag, theme="light"):
        st, d = self.req("POST", "/api/jot/save", {"cat": "idea", "title": "周报草稿", "body": "第一版正文"})
        self.assertEqual(st, 200, d)
        nid = d["item"]["id"]
        pg, fr, errs = self.page("notes", w, h, mobile, theme)
        self.wait_text(fr, "#nbList", "周报草稿")
        fr.click('.nb-item[data-id="%s"] .nb-it-main' % nid)
        fr.wait_for_function("() => document.getElementById('nbEdMask').classList.contains('open') && !document.getElementById('nbEdBody').disabled"
                             " && document.getElementById('nbEdBody').value.indexOf('第一版') >= 0", timeout=10000)
        body = fr.locator("#nbEdBody")
        body.click()
        body.press("End")
        body.type("，我这边还没保存的一句")
        mine = body.input_value()
        # 「另一台设备」改了同一篇（带上一版 rev，服务器接受）
        st, d2 = self.req("POST", "/api/jot/save", {"id": nid, "rev": d["item"]["rev"], "cat": "idea", "title": "周报（张三改过）",
                                                     "body": "另一台设备写的正文"}, headers={"X-WB-Client": "otherdevice2"})
        self.assertEqual(st, 200, d2)
        fr.wait_for_function("() => { var b = document.getElementById('nbEdBanner'); return b && !b.hidden && b.textContent.indexOf('载入最新') >= 0; }",
                             timeout=12000)
        self.assertEqual(body.input_value(), mine, "未保存的内容不被覆盖")
        fr.wait_for_timeout(2000)   # 自动保存的时间（1.5 秒）过了：别处改过时不自动保存（不撞冲突、不覆盖），横幅还在
        self.assertEqual(body.input_value(), mine)
        self.assertIn("载入最新", fr.inner_text("#nbEdBanner"))
        self.assertIn("别处改过", fr.inner_text("#nbEdSt"))
        self.wait_text(fr, "#nbList", "周报（张三改过）")   # 后面的列表照样更新
        fr.wait_for_timeout(300)
        shot = os.path.join(SHOTS, "live-notes-banner-%s.png" % tag)
        fr.locator("#nbEdMask .nb-ed, #nbEdMask [role=dialog], #nbEdMask > *").first.screenshot(path=shot)
        pg.screenshot(path=os.path.join(SHOTS, "live-notes-banner-%s-page.png" % tag))
        probs = self.check_box(fr, "#nbEdBanner")
        self.assertEqual(probs, [], probs)
        # 用户点「载入最新」才换成那边的
        fr.click("#nbLiveLoad")
        fr.wait_for_function("() => document.getElementById('nbEdBanner').hidden", timeout=5000)
        self.assertEqual(body.input_value(), "另一台设备写的正文")
        self.assertEqual(errs, [])
        return shot

    def test_notes_editor_banner_desktop(self):
        self._notes_editor_conflict(1280, 860, False, "desktop")

    def test_notes_editor_banner_mobile(self):
        self._notes_editor_conflict(390, 844, True, "mobile")

    # ---------------------------------------------------------------- 待办编辑框：WBC.staleBar 提示条（桌面 / 手机、浅 / 深）
    def _todo_form_bar(self, w, h, mobile, tag, theme):
        pg, fr, errs = self.page("home", w, h, mobile, theme)
        day = fr.evaluate("() => WBCalendar.getSelectedDate()")
        t = self.call("todos.create", {"title": "编辑框里的待办", "due_date": day})["todo"]
        self.wait_text(fr, "#calTodoList", "编辑框里的待办")
        fr.evaluate("() => document.querySelector('#calTable td.cal-pick.sel').click()")
        fr.wait_for_selector("#calDayTodoDialog[open]")
        fr.click('.cal-todo-item[data-id="%s"] [data-act="edit"]' % t["id"])
        fr.wait_for_selector("#calTodoDialog[open]")
        fr.fill("#calTodoTitle", "我正在改的标题（还没保存）")
        self.call("todos.update", {"id": t["id"], "title": "Agent 刚改的标题，比较长一点看看换行会不会溢出"})
        fr.wait_for_selector("#calTodoForm .wbc-stale", timeout=12000)
        self.assertEqual(fr.input_value("#calTodoTitle"), "我正在改的标题（还没保存）", "编辑框里的内容不被覆盖")
        self.assertIn("改过", fr.inner_text("#calTodoForm .wbc-stale"))
        fr.wait_for_timeout(200)
        shot = os.path.join(SHOTS, "live-todo-bar-%s.png" % tag)
        fr.locator("#calTodoDialog").screenshot(path=shot)
        probs = self.check_box(fr, "#calTodoForm .wbc-stale")
        self.assertEqual(probs, [], probs)
        fr.click("#calTodoForm .wbc-st-go")
        self.assertEqual(fr.input_value("#calTodoTitle"), "Agent 刚改的标题，比较长一点看看换行会不会溢出")
        self.assertEqual(errs, [])

    def test_todo_form_bar_desktop_light(self):
        self._todo_form_bar(1280, 860, False, "desktop-light", "light")

    def test_todo_form_bar_mobile_dark(self):
        self._todo_form_bar(390, 844, True, "mobile-dark", "dark")

    # ---------------------------------------------------------------- 列表页：快传 / 导图 / 邮箱草稿不刷新就变
    def test_list_pages_follow(self):
        pg, fr, errs = self.page("files")
        fcore.save_bytes(b"x" * 10, "另一台设备传的.txt", "user", "", "", None)
        self.wait_text(fr, "#fqList", "另一台设备传的.txt")
        self.assertEqual(errs, [])
        pg2, fr2, errs2 = self.page("mindmap")
        fr2.wait_for_function("() => /全部导图 \\d+/.test(document.getElementById('mmChipAll').textContent)", timeout=10000)
        before = fr2.evaluate("() => document.getElementById('mmChipAll').textContent")
        self.call("mindmap.create", {"title": "列表页跟着变的导图", "nodes": ["a"]})
        fr2.wait_for_function("(b) => document.getElementById('mmChipAll').textContent !== b", arg=before, timeout=12000)
        self.assertEqual(errs2, [])


if __name__ == "__main__":
    unittest.main()
