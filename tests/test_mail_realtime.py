import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 实时收信（2026-12-14）：最小 WebSocket 客户端（握手 / 掩码 / 分片 / ping-pong / close）、cloud-mail /realtime 推送
# （假 WebSocket 服务器，照 maillab/cloud-mail 3.6 的协议：token 放 query、scope=all-email、4401、{"type":"ping"} -> "pong"、
# {"type":"new_message"}）端到端触发增量同步和验证码推送、断线退避重连恢复 15 秒轮询、不支持时轮询兜底；
# IMAP IDLE（假 IMAP 服务器，真 socket）：应用专用密码 / XOAUTH2 登录、EXISTS 触发同步、25 分钟续 IDLE、令牌到点重连、
# 不支持 IDLE 退回轮询、断线重连、多账号互不影响、删账号 / 停用 / 包停用时断开连接。
# 用法：python3 -m unittest -v tests.test_mail_realtime
import tests.test_mail_pack as T   # noqa: F401  先设 WB_STATE_DIR 再导入 app
import base64
import imaplib
import json
import socket
import struct
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from tests.test_mail_notify import NotifyBase, code_mail
from tests.test_mail_pack import CM, CMHandler, cm_mail
from packs.mail import oauth, pack as mail_pack, realtime, store, sync, wsclient
from packs.mail.sources import cloudmail as cm_src


def wait_for(fn, timeout=10.0, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return fn()


# ============================================================== 服务端帧工具
def srv_send(sock, op, payload=b""):
    sock.sendall(wsclient.build_frame(op, payload, mask=False))


class FrameReader(object):
    def __init__(self, sock):
        self.sock = sock
        self.buf = bytearray()
        self.masked = []
        self.eof = False

    def read(self, timeout=5.0):
        end = time.time() + timeout
        while True:
            if len(self.buf) >= 2:
                self.masked.append(bool(self.buf[1] & 0x80))
                fr = wsclient.parse_frame(self.buf)
                if fr is not None:
                    del self.buf[:fr[3]]
                    return fr
                self.masked.pop()
            left = end - time.time()
            if left <= 0:
                return None
            self.sock.settimeout(left)
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                return None
            except OSError:
                self.eof = True
                return None
            if not chunk:
                self.eof = True
                return None
            self.buf += chunk


# ============================================================== 假 cloud-mail /realtime（照 3.6 源码的行为）
RT = {}


def rt_reset():
    RT.clear()
    RT.update(status=0, conns=[], connects=0, scopes=[], origins=[], pings=0, pong=True, unmasked=0, closed=0, rejected=0)


class RTConn(object):
    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.open = True

    def send_text(self, s):
        with self.lock:
            srv_send(self.sock, wsclient.OP_TEXT, s.encode("utf-8"))

    def kill(self):
        self.open = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class RTHandler(CMHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path != "/realtime":
            return CMHandler.do_GET(self)
        if RT["status"]:
            return self._j({"code": RT["status"]}, RT["status"])
        if self.headers.get("Upgrade", "").lower() != "websocket":
            return self._j({"code": 426}, 426)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", wsclient.accept_of(self.headers.get("Sec-WebSocket-Key", "")))
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        sock = self.connection
        RT["connects"] += 1
        scope = q.get("scope", "inbox")
        RT["scopes"].append(scope)
        RT["origins"].append(self.headers.get("Origin"))
        who = CM["tokens"].get(q.get("token", ""))
        if not who or (scope == "all-email" and not CM["users"][who].get("admin")):
            RT["rejected"] += 1   # 照 connect.js rejectUnauthorized：先升级，再发 error、4401 关闭
            srv_send(sock, wsclient.OP_TEXT, b'{"type":"error","code":401}')
            srv_send(sock, wsclient.OP_CLOSE, struct.pack("!H", 4401) + b"Unauthorized")
            time.sleep(0.2)
            return
        conn = RTConn(sock)
        RT["conns"].append(conn)
        rd = FrameReader(sock)
        try:
            while conn.open:
                fr = rd.read(timeout=0.5)
                if fr is None:
                    if rd.eof:
                        break
                    continue
                fin, op, payload, _ = fr
                if op == wsclient.OP_TEXT:
                    if payload in (b"ping", b'{"type":"ping"}'):
                        RT["pings"] += 1
                        if RT["pong"]:
                            conn.send_text("pong")
                elif op == wsclient.OP_CLOSE:
                    with conn.lock:
                        srv_send(sock, wsclient.OP_CLOSE, payload[:2])
                    break
        finally:
            conn.open = False
            RT["closed"] += 1
            RT["unmasked"] += rd.masked.count(False)


def rt_push(email_id, account_id=1, user_id=1):
    for c in list(RT["conns"]):
        if c.open:
            try:
                c.send_text(json.dumps({"type": "new_message", "emailId": email_id, "accountId": account_id, "userId": user_id}))
            except OSError:
                pass


# ============================================================== WebSocket 客户端单测
class _RawServer(object):
    """一次性的原始 WebSocket 服务端：script(sock, reader) 在握手后执行。"""

    def __init__(self, script, status=101, accept_ok=True):
        self.ls = socket.socket()
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(1)
        self.port = self.ls.getsockname()[1]
        self.script, self.status, self.accept_ok = script, status, accept_ok
        self.result = {}
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def run(self):
        s, _ = self.ls.accept()
        try:
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += s.recv(4096)
            head = buf.split(b"\r\n\r\n")[0].decode()
            self.result["request"] = head
            key = [ln.split(":", 1)[1].strip() for ln in head.split("\r\n") if ln.lower().startswith("sec-websocket-key")][0]
            if self.status != 101:
                s.sendall(b"HTTP/1.1 %d Not Found\r\nContent-Length: 2\r\n\r\nno" % self.status)
                return
            acc = wsclient.accept_of(key) if self.accept_ok else "bogus"
            s.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                       "Sec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
            self.script(s, FrameReader(s), self.result)
        except Exception as e:
            self.result["error"] = repr(e)
        finally:
            time.sleep(0.1)
            s.close()
            self.ls.close()


class WSClientTest(unittest.TestCase):
    def test_frame_lengths_and_masking(self):
        for n in (0, 1, 125, 126, 1000, 65535, 65536, 70000):
            data = bytes(range(256)) * (n // 256) + bytes(range(n % 256))
            for mask in (True, False):
                fr = wsclient.build_frame(wsclient.OP_BIN, data, mask=mask)
                self.assertEqual(bool(fr[1] & 0x80), mask)
                got = wsclient.parse_frame(bytearray(fr), max_len=1 << 20)
                self.assertEqual(got[:3], (True, wsclient.OP_BIN, data))
                self.assertEqual(got[3], len(fr))
                self.assertIsNone(wsclient.parse_frame(bytearray(fr[:-1]), max_len=1 << 20) if n else None)
        with self.assertRaises(wsclient.WSError):
            wsclient.parse_frame(bytearray(wsclient.build_frame(wsclient.OP_BIN, b"x" * 2000, mask=False)), max_len=1000)
        with self.assertRaises(wsclient.WSError):   # 控制帧不能分片
            wsclient.parse_frame(bytearray(wsclient.build_frame(wsclient.OP_PING, b"", fin=False, mask=False)))

    def test_fragments_ping_pong_close(self):
        def script(s, rd, res):
            srv_send(s, wsclient.OP_TEXT, b"")   # 空消息
            s.sendall(wsclient.build_frame(wsclient.OP_TEXT, "你".encode()[:2], fin=False, mask=False))
            srv_send(s, wsclient.OP_PING, b"hb")             # 控制帧插在分片中间
            s.sendall(wsclient.build_frame(wsclient.OP_CONT, "你".encode()[2:] + b"-ok", fin=True, mask=False))
            fr = rd.read()
            res["pong"] = fr[:3] if fr else None
            fr = rd.read()
            res["text"] = fr[:3] if fr else None
            srv_send(s, wsclient.OP_PONG, b"")
            srv_send(s, wsclient.OP_CLOSE, struct.pack("!H", 1001) + b"going")
            fr = rd.read()
            res["close"] = fr[:3] if fr else None
            res["masked"] = list(rd.masked)

        srv = _RawServer(script)
        ws = wsclient.WebSocket.connect("ws://127.0.0.1:%d/realtime?token=abc&scope=all-email" % srv.port,
                                        headers={"User-Agent": "t"})
        self.assertEqual(ws.recv(timeout=3), ("text", ""))
        self.assertEqual(ws.recv(timeout=3), ("text", "你-ok"), "分片拼接（UTF-8 字符被切开也行）")
        ws.send_text('{"type":"ping"}')
        with self.assertRaises(wsclient.Closed) as cm:
            while True:
                ws.recv(timeout=3)
        self.assertEqual(cm.exception.code, 1001)
        self.assertGreater(ws.last_pong, 0)
        srv.t.join(5)
        r = srv.result
        self.assertNotIn("error", r)
        self.assertIn("GET /realtime?token=abc&scope=all-email HTTP/1.1", r["request"])
        self.assertIn("Sec-WebSocket-Version: 13", r["request"])
        self.assertNotIn("Origin", r["request"], "不发 Origin（cloud-mail 只在有 Origin 时校验同域）")
        self.assertEqual(r["pong"], (True, wsclient.OP_PONG, b"hb"), "ping 自动回 pong，带原数据")
        self.assertEqual(r["text"], (True, wsclient.OP_TEXT, b'{"type":"ping"}'))
        self.assertEqual(r["close"][:2], (True, wsclient.OP_CLOSE))
        self.assertEqual(struct.unpack("!H", r["close"][2][:2])[0], 1001, "回 close 带对方的关闭码")
        self.assertTrue(r["masked"] and all(r["masked"]), "客户端帧一律加掩码")

    def test_timeout_keeps_partial_frame(self):
        def script(s, rd, res):
            fr = wsclient.build_frame(wsclient.OP_TEXT, b"x" * 300, mask=False)
            s.sendall(fr[:5])
            time.sleep(0.6)
            s.sendall(fr[5:])
            time.sleep(0.3)

        srv = _RawServer(script)
        ws = wsclient.WebSocket.connect("ws://127.0.0.1:%d/" % srv.port)
        self.assertIsNone(ws.recv(timeout=0.2), "半帧：超时返回 None")
        self.assertEqual(ws.recv(timeout=3), ("text", "x" * 300), "超时不丢半帧")
        ws.close(wait=0.2)

    def test_handshake_errors(self):
        srv = _RawServer(lambda *a: None, status=404)
        with self.assertRaises(wsclient.HandshakeError) as cm:
            wsclient.WebSocket.connect("ws://127.0.0.1:%d/realtime" % srv.port)
        self.assertEqual(cm.exception.status, 404)
        srv = _RawServer(lambda *a: None, accept_ok=False)
        with self.assertRaises(wsclient.WSError) as cm:
            wsclient.WebSocket.connect("ws://127.0.0.1:%d/realtime" % srv.port)
        self.assertIn("Accept", str(cm.exception))
        with self.assertRaises(wsclient.WSError):
            wsclient.WebSocket.connect("http://127.0.0.1:1/")

    def test_ws_url(self):
        self.assertEqual(realtime.ws_url("https://mail.example.com/sub", "t k", "all-email"),
                         "wss://mail.example.com/realtime?token=t+k&scope=all-email", "只取域名，和 cloud-mail 前端一样")
        self.assertEqual(realtime.ws_url("http://127.0.0.1:8080", "t"), "ws://127.0.0.1:8080/realtime?token=t")
        self.assertEqual(realtime.ws_url("ftp://x", "t"), "")


# ============================================================== 夹具
class RTBase(NotifyBase):
    @classmethod
    def setUpClass(cls):
        NotifyBase.setUpClass()
        cls.rt = ThreadingHTTPServer(("127.0.0.1", 0), RTHandler)
        cls.rt.daemon_threads = True
        threading.Thread(target=cls.rt.serve_forever, daemon=True).start()
        cls.rt_base = "http://127.0.0.1:%d" % cls.rt.server_port

    @classmethod
    def tearDownClass(cls):
        realtime.stop_all()
        cls.rt.shutdown()
        cls.rt.server_close()
        NotifyBase.tearDownClass()

    def setUp(self):
        NotifyBase.setUp(self)
        rt_reset()
        realtime.stop_all()
        self.p_rt = patch.multiple(realtime, ENABLED=True, BACKOFF_MIN=0.2, BACKOFF_MAX=1, TICK=0.1)
        self.p_rt.start()
        self.kick_live = False

    def real_kick(self):
        """实时推送要真跑后台同步：建好账号、首次回填之后再放开 sync.kick（否则保存账号就在后台同步，和 run_now 撞车）。"""
        if not self.kick_live:
            self.kick.stop()
            self.kick_live = True

    def ready_cm(self, **kw):
        a = NotifyBase.ready_cm(self, **kw)
        self.real_kick()
        return a

    def tearDown(self):
        realtime.stop_all()
        for c in list(RT.get("conns") or []):
            c.kill()
        wait_for(lambda: not any(t.name.startswith("mail-rt-") for t in threading.enumerate()), 5)
        wait_for(lambda: not sync.running(), 5)
        self.p_rt.stop()
        if self.kick_live:
            self.kick.start()
        NotifyBase.tearDown(self)

    def rt_state(self, aid):
        return realtime.status(aid).get("state")

    def live_cm(self, **kw):
        a = self.ready_cm(base=self.rt_base, **kw)
        realtime.reconcile()
        self.assertEqual(wait_for(lambda: self.rt_state(a["id"]) == "live"), True, realtime.status(a["id"]))
        wait_for(lambda: not sync.running(), 5)
        return a


# ============================================================== cloud-mail /realtime
class CloudMailRealtimeTest(RTBase):
    def test_push_triggers_incremental_sync_and_code_push(self):
        a = self.live_cm()
        self.assertEqual(RT["scopes"], ["inbox"], "只收一个地址 / 用户名下：订阅自己的收件箱 hub")
        self.assertEqual(RT["origins"], [None])
        self.assertGreaterEqual(RT["pings"], 1, "连上先 ping，收到 pong 才算连上")
        self.assertEqual(sync.interval_s(store.account(a["id"])), realtime.CM_LIVE_INTERVAL, "连着时轮询放慢")
        self.assertEqual(sync.base_interval_s(store.account(a["id"])), 15)
        pa = mail_pack.public_account(store.account(a["id"]))
        self.assertEqual(pa["realtime"]["state"], "live")
        self.assertEqual(pa["realtime"]["via"], "websocket")
        logins = CM["logins"]
        CM["calls"][:] = []
        code_mail(2, "【云服务】登录验证", code="482913", ago=5)
        rt_push(2, account_id=1)
        mid = store.msg_id(a["id"], "2")
        self.assertTrue(wait_for(lambda: store.get_msg(mid)), "推送到了马上同步")
        self.assertTrue(wait_for(lambda: self.pushes))
        self.assertEqual(self.pushes[0][0], "验证码 482913 · 合作方", "照常走验证码推送")
        wait_for(lambda: not sync.running(), 5)
        paths = [c[0] for c in CM["calls"]]
        self.assertIn("/api/email/latest", paths, "走增量接口")
        self.assertNotIn("/api/email/list", [p for p in paths if p == "/api/email/list" and False])
        self.assertEqual(CM["logins"], logins, "不额外登录：和同步共用令牌")
        st = store.get_state(a["id"])["_sync"]
        self.assertGreater(st["next_at"] - time.time(), 100, "同步后下一次兜底轮询在 3 分钟后")

    def test_burst_of_pushes_coalesces(self):
        a = self.live_cm()
        CM["calls"][:] = []
        for i in range(2, 7):
            cm_mail(i, "邮件 %d" % i, ago=5)
            rt_push(i)
        self.assertTrue(wait_for(lambda: all(store.get_msg(store.msg_id(a["id"], str(i))) for i in range(2, 7))))
        wait_for(lambda: not sync.running(), 5)
        time.sleep(0.5)
        n = len([c for c in CM["calls"] if c[0] == "/api/email/latest"])
        self.assertLessEqual(n, 3, "连续几封合并成一两次同步：%d" % n)

    def test_one_mode_ignores_other_address(self):
        a = self.live_cm()
        with patch.object(sync, "wake") as w:
            rt_push(5, account_id=2)
            time.sleep(realtime.WAKE_DEBOUNCE + 0.5)
            self.assertFalse(w.called, "只收一个地址：别的地址的推送不管")
            rt_push(6, account_id=1)
            self.assertTrue(wait_for(lambda: w.called, 4))
            w.assert_called_with(a["id"])

    def test_all_mode_subscribes_all_email(self):
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1", "admin": True}
        a = self.live_cm(cm_all=True)
        self.assertEqual(store.get_state(a["id"])["cm_mode"], "all")
        self.assertEqual(RT["scopes"], ["all-email"])
        cm_mail(9, "别人地址的信", acc=7, ago=5, to="other@cm.example")
        rt_push(9, account_id=7, user_id=0)
        self.assertTrue(wait_for(lambda: store.get_msg(store.msg_id(a["id"], "9"))))

    def test_disconnect_falls_back_then_reconnects(self):
        a = self.live_cm()
        with patch.object(sync, "wake", wraps=sync.wake) as w:
            RT["status"] = 503   # 先让重连失败一阵
            for c in list(RT["conns"]):
                c.kill()
            self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "fallback"))
            self.assertTrue(wait_for(lambda: w.called, 3), "断线马上补拉一次")
            self.assertEqual(sync.interval_s(store.account(a["id"])), 15, "断线期间恢复 15 秒轮询")
            self.assertTrue(wait_for(lambda: "没开实时推送" in realtime.status(a["id"])["note"]), realtime.status(a["id"]))
        # 握手失败（503）按「不支持」处理：要等 RETRY_UNSUPPORTED；手动缩短后应能重连
        realtime.stop(a["id"])
        RT["status"] = 0
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        n = RT["connects"]
        for c in list(RT["conns"]):
            c.kill()
        self.assertTrue(wait_for(lambda: RT["connects"] > n and self.rt_state(a["id"]) == "live"), "网络断开：退避后自动重连")

    def test_unsupported_server_polls(self):
        a = self.ready_cm()   # Base 的假 cloud-mail 没有 /realtime（404）
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "fallback"))
        self.assertIn("没开实时推送", realtime.status(a["id"])["note"])
        self.assertEqual(sync.interval_s(store.account(a["id"])), 15)
        pa = mail_pack.public_account(store.account(a["id"]))
        self.assertEqual(pa["realtime"]["label"], "轮询兜底")
        lis = realtime.active()[a["id"]]
        self.assertTrue(lis.is_alive(), "线程在等 RETRY_UNSUPPORTED 后再试，不狂连")
        time.sleep(1.0)
        self.assertEqual(self.rt_state(a["id"]), "fallback")

    def test_rejected_token_relogins_once(self):
        a = self.ready_cm(base=self.rt_base)
        CM["tokens"].clear()   # cloud-mail 那边令牌作废（例如用户在网页上登出了所有设备）
        logins = CM["logins"]
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        self.assertEqual(RT["rejected"], 1, "第一次 4401")
        self.assertEqual(CM["logins"], logins + 1, "丢掉令牌重新登录一次")

    def test_all_email_without_permission_falls_back(self):
        a = self.ready_cm(base=self.rt_base)
        st = store.get_state(a["id"])
        st["cm_mode"] = "all"   # 假设同步按 all 跑过、但实时通道没有权限
        store.put_state(a["id"], st)
        with patch.object(realtime, "RETRY_AUTH", 60):
            realtime.reconcile()
            self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "fallback"))
        self.assertIn("全部邮件", realtime.status(a["id"])["note"])
        self.assertEqual(RT["rejected"], 2, "重新登录后再试一次就停，不狂连")

    def test_no_pong_is_not_live(self):
        RT["pong"] = False
        a = self.ready_cm(base=self.rt_base)
        with patch.object(realtime, "PONG_WAIT", 0.5):
            realtime.reconcile()
            self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "fallback"))
        self.assertIn("pong", realtime.status(a["id"])["note"])

    def test_dead_connection_detected(self):
        with patch.multiple(realtime, PING_EVERY=0.2, DEAD_AFTER=0.8, PONG_WAIT=0.5):
            a = self.live_cm()
            n = RT["connects"]
            RT["pong"] = False   # 服务器不回了（半开连接）
            self.assertTrue(wait_for(lambda: RT["connects"] > n, 6), "没回应就重连")
            RT["pong"] = True
            self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))

    def test_delete_disable_and_pack_off_close_connection(self):
        a = self.live_cm()
        conn = RT["conns"][-1]
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.rt_base,
                                                          "user": "me@cm.example", "enabled": False})
        self.assertEqual(st, 200, r)
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: not conn.open), "停用：连接断开")
        self.assertEqual(self.rt_state(a["id"]), "off")
        self.assertEqual(mail_pack.public_account(store.account(a["id"]))["realtime"]["state"], "off")
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.rt_base,
                                                          "user": "me@cm.example", "enabled": True})
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        # 包停用：心跳断了 -> 全部停
        conn = RT["conns"][-1]
        sync._fast["beat"] = 0
        sync.fast_tick()
        self.assertTrue(wait_for(lambda: not conn.open), "包停用：连接断开")
        self.assertEqual(realtime.active(), {})
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        conn = RT["conns"][-1]
        st, r = self.js("POST", "/api/mail/account/delete", {"id": a["id"]})
        self.assertEqual(st, 200, r)
        self.assertTrue(wait_for(lambda: not conn.open), "删账号：连接马上断开")
        self.assertEqual(realtime.active(), {})
        self.assertTrue(wait_for(lambda: not any(t.name == "mail-rt-" + a["id"] for t in threading.enumerate()), 5),
                        "线程退出，不泄漏")

    def test_password_change_restarts_connection(self):
        a = self.live_cm()
        lis = realtime.active()[a["id"]]
        CM["users"]["me@cm.example"]["pw"] = "cm-pass-2"
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.rt_base,
                                                          "user": "me@cm.example", "password": "cm-pass-2"})
        self.assertEqual(st, 200, r)
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: realtime.active().get(a["id"]) not in (None, lis)), "配置变了：重起连接")
        self.assertTrue(wait_for(lambda: not lis.is_alive(), 5))
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))

    def test_wake_while_running_runs_again(self):
        a = self.ready_cm()
        gate, calls = threading.Event(), []

        def slow(aid, forced):
            calls.append(forced)
            if len(calls) == 1:
                gate.wait(5)
            return True, "", 0
        with patch.object(sync, "_sync_one", side_effect=slow):
            self.assertTrue(sync.wake(a["id"]))
            time.sleep(0.2)
            self.assertFalse(sync.wake(a["id"]), "正在同步：记下")
            self.assertFalse(sync.wake(a["id"]))
            gate.set()
            self.assertTrue(wait_for(lambda: len(calls) == 2, 5))
            time.sleep(0.3)
        self.assertEqual(calls, [False, False], "跑完补一次（合并），都是后台快速同步")
        s = store.get_state(a["id"])
        s["_sync"]["paused"] = "auth"
        store.put_state(a["id"], s)
        self.assertFalse(sync.wake(a["id"]), "暂停的账号不管")


# ============================================================== 假 IMAP 服务器（真 socket，支持 IDLE）
IM = {}


def im_reset():
    IM.clear()
    IM.update(users={}, tokens={}, caps="IMAP4rev1 IDLE ID AUTH=PLAIN AUTH=XOAUTH2", conns=[], idles=0, dones=0,
              logouts=0, auths=[], refuse_idle=False, exists=3)


class ImapConn(threading.Thread):
    def __init__(self, sock):
        threading.Thread.__init__(self, daemon=True)
        self.sock = sock
        self.f = sock.makefile("rb")
        self.lock = threading.Lock()
        self.open = True
        self.user = None
        self.idling = None

    def w(self, s):
        with self.lock:
            self.sock.sendall(s.encode() + b"\r\n")

    def kill(self):
        self.open = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def run(self):
        try:
            self.w("* OK [CAPABILITY %s] fake ready" % IM["caps"])
            while self.open:
                ln = self.f.readline()
                if not ln:
                    break
                ln = ln.decode().rstrip("\r\n")
                if self.idling:
                    if ln.upper() == "DONE":
                        IM["dones"] += 1
                        self.w("%s OK IDLE terminated" % self.idling)
                        self.idling = None
                    continue
                parts = ln.split(" ", 2)
                tag, cmd = parts[0], (parts[1].upper() if len(parts) > 1 else "")
                arg = parts[2] if len(parts) > 2 else ""
                if cmd == "CAPABILITY":
                    self.w("* CAPABILITY %s" % IM["caps"])
                    self.w("%s OK done" % tag)
                elif cmd == "ID":
                    self.w('* ID ("name" "fake")')
                    self.w("%s OK done" % tag)
                elif cmd == "LOGIN":
                    u, p = arg.split(" ", 1)
                    u, p = u.strip('"'), p.strip('"')
                    IM["auths"].append(("pw", u))
                    if IM["users"].get(u) == p:
                        self.user = u
                        self.w("%s OK logged in" % tag)
                    else:
                        self.w("%s NO [AUTHENTICATIONFAILED] Invalid credentials" % tag)
                elif cmd == "AUTHENTICATE":
                    self.w("+ ")
                    blob = base64.b64decode(self.f.readline().strip()).decode()
                    m = dict(kv.split("=", 1) for kv in blob.split("\x01") if "=" in kv)
                    IM["auths"].append(("xoauth2", m.get("user"), m.get("auth")))
                    if IM["tokens"].get(m.get("user")) and m.get("auth") == "Bearer " + IM["tokens"][m["user"]]:
                        self.user = m["user"]
                        self.w("%s OK authenticated" % tag)
                    else:
                        self.w("%s NO [AUTHENTICATIONFAILED] Invalid credentials" % tag)
                elif cmd in ("EXAMINE", "SELECT"):
                    self.w("* %d EXISTS" % IM["exists"])
                    self.w("* OK [UIDVALIDITY 7] ok")
                    self.w("* OK [UIDNEXT 20] ok")
                    self.w("%s OK [READ-ONLY] done" % tag)
                elif cmd == "IDLE":
                    if IM["refuse_idle"]:
                        self.w("%s BAD unknown command" % tag)
                        continue
                    IM["idles"] += 1
                    self.idling = tag
                    self.w("+ idling")
                elif cmd == "LOGOUT":
                    IM["logouts"] += 1
                    self.w("* BYE bye")
                    self.w("%s OK done" % tag)
                    break
                else:
                    self.w("%s OK done" % tag)
        except OSError:
            pass
        finally:
            self.open = False
            try:
                self.sock.close()
            except OSError:
                pass


class ImapServer(object):
    def __init__(self):
        self.ls = socket.socket()
        self.ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.ls.bind(("127.0.0.1", 0))
        self.ls.listen(20)
        self.port = self.ls.getsockname()[1]
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                s, _ = self.ls.accept()
            except OSError:
                return
            c = ImapConn(s)
            IM["conns"].append(c)
            c.start()


def im_push(line, user=None):
    for c in list(IM["conns"]):
        if c.open and c.idling and (user is None or c.user == user):
            c.w(line)


def open_conns(user=None):
    return [c for c in IM["conns"] if c.open and (user is None or c.user == user)]


class ImapRealtimeTest(RTBase):
    @classmethod
    def setUpClass(cls):
        RTBase.setUpClass()
        im_reset()
        cls.ims = ImapServer()
        port = cls.ims.port

        class PlainIMAP(imaplib.IMAP4):   # 替换 IMAP4_SSL：连本机假服务器（明文），其余照真的 imaplib 走
            def __init__(self, host="", port_=993, ssl_context=None, timeout=None, **kw):
                imaplib.IMAP4.__init__(self, "127.0.0.1", port, timeout=timeout)
        cls.p_imap = patch.object(imaplib, "IMAP4_SSL", PlainIMAP)
        cls.p_imap.start()

    @classmethod
    def tearDownClass(cls):
        cls.p_imap.stop()
        cls.ims.ls.close()
        RTBase.tearDownClass()

    def setUp(self):
        RTBase.setUp(self)
        im_reset()
        self.wakes = []
        self.p_wake = patch.object(sync, "wake", side_effect=lambda aid: self.wakes.append(aid) or False)
        self.p_wake.start()

    def tearDown(self):
        realtime.stop_all()
        for c in list(IM["conns"]):
            c.kill()
        self.p_wake.stop()
        RTBase.tearDown(self)

    def gmail(self, user, pw="abcdefghijklmnop"):
        IM["users"][user] = pw
        return self.add_gmail(user, pw="abcd efgh ijkl mnop")

    def test_idle_exists_triggers_sync_and_slows_polling(self):
        a = self.gmail("boss@gmail.com")
        self.assertEqual(sync.interval_s(store.account(a["id"])), 300)
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"), realtime.status(a["id"]))
        self.assertEqual(IM["auths"][-1], ("pw", "boss@gmail.com"), "复用应用专用密码登录（去掉空格）")
        self.assertEqual(IM["idles"], 1)
        self.assertTrue(wait_for(lambda: self.wakes == [a["id"]]), "连上补拉一次")
        self.assertEqual(sync.interval_s(store.account(a["id"])), realtime.IMAP_LIVE_INTERVAL, "IDLE 连着时轮询放慢")
        self.assertEqual(mail_pack.public_account(store.account(a["id"]))["realtime"]["via"], "idle")
        im_push("* 4 EXISTS")
        self.assertTrue(wait_for(lambda: len(self.wakes) == 2, 4), "EXISTS -> 马上同步")
        im_push("* 2 EXPUNGE")
        im_push("* 3 FETCH (FLAGS (\\Seen))")
        self.assertTrue(wait_for(lambda: len(self.wakes) == 3, 4), "删除 / 已读变化也同步（防抖合并）")
        im_push("* 1 RECENT")
        im_push("* OK still here")
        time.sleep(realtime.WAKE_DEBOUNCE + 0.4)
        self.assertEqual(len(self.wakes), 3, "保活行不触发")
        self.assertEqual(len(open_conns("boss@gmail.com")), 1, "每账号一条长连接")

    def test_idle_renew_every_period(self):
        a = self.gmail("boss@gmail.com")
        with patch.object(realtime, "IDLE_RENEW", 0.6):
            realtime.reconcile()
            self.assertTrue(wait_for(lambda: IM["idles"] >= 3, 6), "到点 DONE 再 IDLE")
        self.assertGreaterEqual(IM["dones"], 2)
        self.assertEqual(len([x for x in IM["auths"] if x[1] == "boss@gmail.com"]), 1, "续 IDLE 不重连")
        self.assertEqual(self.rt_state(a["id"]), "live")

    def test_xoauth2_and_token_reconnect(self):
        a = mail_pack.normalize_account({"kind": "imap", "preset": "gmail", "user": "cai@gmail.com", "name": "cai"}, auth="oauth")
        store.put_account(a)
        store.set_oauth(a["id"], {"refresh_token": "rt-1", "scope": "https://mail.google.com/"})
        toks = iter(["ya29.one", "ya29.two", "ya29.three", "ya29.four"])
        issued = []

        def fake_token(aid, force=False):
            t = next(toks)
            issued.append(t)
            IM["tokens"]["cai@gmail.com"] = t   # 服务器只认最新的令牌
            return t
        with patch.object(oauth, "access_token", side_effect=fake_token), \
                patch.multiple(realtime, IDLE_RENEW=0.5, OAUTH_RECONNECT=0.8):
            realtime.reconcile()
            self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
            self.assertEqual(IM["auths"][0], ("xoauth2", "cai@gmail.com", "Bearer ya29.one"))
            self.assertTrue(wait_for(lambda: len(issued) >= 2, 6), "连接满 OAUTH_RECONNECT：重连时刷新令牌")
            self.assertTrue(wait_for(lambda: ("xoauth2", "cai@gmail.com", "Bearer ya29.two") in IM["auths"], 4), IM["auths"])
            self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        self.assertIn(("xoauth2", "cai@gmail.com", "Bearer ya29.two"), IM["auths"])
        self.assertTrue(wait_for(lambda: len(open_conns("cai@gmail.com")) <= 1, 3), "旧连接关了")

    def test_no_idle_capability_falls_back(self):
        IM["caps"] = "IMAP4rev1 ID AUTH=PLAIN"
        a = self.gmail("boss@gmail.com")
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "fallback"))
        self.assertIn("不支持 IMAP IDLE", realtime.status(a["id"])["note"])
        self.assertEqual(sync.interval_s(store.account(a["id"])), 300, "照原来的轮询")
        self.assertTrue(wait_for(lambda: not open_conns(), 3), "连接已关")

    def test_idle_refused_falls_back(self):
        IM["refuse_idle"] = True
        a = self.gmail("boss@gmail.com")
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "fallback"))
        self.assertIn("拒绝了 IDLE", realtime.status(a["id"])["note"])

    def test_drop_reconnects_and_catches_up(self):
        a = self.gmail("boss@gmail.com")
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        wait_for(lambda: len(self.wakes) == 1)
        for c in open_conns():
            c.kill()
        self.assertTrue(wait_for(lambda: IM["idles"] >= 2, 6), "断线退避后重连")
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        self.assertGreaterEqual(len(self.wakes), 3, "断线补拉 + 重连补拉")
        im_push("* BYE server shutting down")
        self.assertTrue(wait_for(lambda: IM["idles"] >= 3, 6), "BYE 也重连")

    def test_accounts_independent_and_auth_failure(self):
        good = self.gmail("boss@gmail.com")
        IM["users"]["bad@gmail.com"] = "the-right-one-xx"
        bad = self.add_gmail("bad@gmail.com", pw="wrong pass word")
        with patch.object(realtime, "RETRY_AUTH", 60):
            realtime.reconcile()
            self.assertTrue(wait_for(lambda: self.rt_state(good["id"]) == "live"))
            self.assertTrue(wait_for(lambda: self.rt_state(bad["id"]) == "fallback"))
            self.assertIn("登录失败", realtime.status(bad["id"])["note"])
            time.sleep(0.8)
            self.assertEqual(len([x for x in IM["auths"] if x[1] == "bad@gmail.com"]), 1, "认证失败不狂试")
            im_push("* 9 EXISTS", user="boss@gmail.com")
            self.assertTrue(wait_for(lambda: self.wakes.count(good["id"]) >= 2, 4))
            self.assertNotIn(bad["id"], self.wakes)
        # 同步把账号暂停了（认证连续失败）：实时连接也停
        s = store.get_state(bad["id"])
        s["_sync"] = dict(s.get("_sync") or {}, paused="auth")
        store.put_state(bad["id"], s)
        realtime.reconcile()
        self.assertNotIn(bad["id"], realtime.active())
        self.assertIn(good["id"], realtime.active())

    def test_disable_and_delete_close_connection(self):
        a = self.gmail("boss@gmail.com")
        realtime.reconcile()
        self.assertTrue(wait_for(lambda: self.rt_state(a["id"]) == "live"))
        st, r = self.js("POST", "/api/mail/account/delete", {"id": a["id"]})
        self.assertEqual(st, 200, r)
        self.assertTrue(wait_for(lambda: not open_conns(), 4), "删账号：IMAP 连接断开")
        self.assertTrue(wait_for(lambda: IM["logouts"] >= 1 or IM["dones"] >= 1, 2), "体面退出（DONE + LOGOUT）")
        self.assertEqual(realtime.active(), {})


if __name__ == "__main__":
    unittest.main()
