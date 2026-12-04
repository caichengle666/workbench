import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 邮箱回信：先草稿、后确认发送（2026-12-02）。复用 test_mail_pack 的夹具（假 IMAP、假 cloud-mail、临时运行目录），
# 再加一个本地线程跑的假 SMTP 服务器（465 隐式 SSL / 587 STARTTLS，AUTH PLAIN / LOGIN / XOAUTH2）。
import tests.test_mail_pack as T   # noqa: F401  先设 WB_STATE_DIR 再导入 app
import base64
import email
import email.policy
import imaplib
import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tests.test_mail_pack import Base, CM, CMHandler, FakeIMAP, SERVERS, make_mail, new_box, put_mail, sync_playwright, SHOTS
from wbcore import chat as chat_mod
from wbcore import agent_confirm  # noqa: E402
from wbcore import config as wbconfig
from wbcore import util as wbutil
from wbcore.plugins import capabilities as caps
from wbcore.plugins import handoff as handoff_mod
from packs.mail import drafts, draftweb, oauth, pack as mail_pack, sender, store, views
from packs.mail.sources import SourceError


# ============================================================== 假 SMTP 服务器

def _log_text():
    with open(os.path.join(T._WB_TEST_STATE, "data", "plugin_calls.log"), encoding="utf-8") as f:
        return f.read()

class FakeSMTP(object):
    """一个 SMTP 服务器线程。mode: ssl（连上就 TLS，465）/ starttls（587，要先 STARTTLS 才给 AUTH）。
    users {用户: 密码}；tokens {(用户, access token)}；reject 拒收的收件人；hang=True 连上后一直不说话（测超时）。
    每个连接记一条 session：auth（机制、用户、密码 / 令牌）、mail_from、rcpts、data。"""

    def __init__(self, mode, cert, key):
        self.mode = mode
        self.users, self.tokens, self.reject = {}, set(), set()
        self.hang = False
        self.sessions = []
        self.sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.sctx.load_cert_chain(cert, key)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def reset(self):
        self.users, self.tokens, self.reject = {}, set(), set()
        self.hang = False
        self.sessions = []

    def _loop(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def close(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _serve(self, c):
        s = {"auth": None, "mail_from": None, "rcpts": [], "data": None, "tls": False}
        self.sessions.append(s)
        try:
            c.settimeout(10)
            if self.mode == "ssl":
                c = self.sctx.wrap_socket(c, server_side=True)
                s["tls"] = True
            if self.hang:
                time.sleep(3)
                return
            f = c.makefile("rb")

            def say(line):
                c.sendall(line.encode() + b"\r\n")

            def rd():
                ln = f.readline()
                if not ln:
                    raise EOFError()
                return ln.decode("utf-8", "replace").rstrip("\r\n")
            say("220 fake.smtp ESMTP")
            authed = False
            while True:
                ln = rd()
                cmd = ln.split(" ", 1)[0].upper()
                arg = ln[len(cmd):].strip()
                if cmd in ("EHLO", "HELO"):
                    caps_ = ["250-fake.smtp", "250-SIZE 10000000", "250-8BITMIME"]
                    if self.mode == "starttls" and not s["tls"]:
                        caps_.append("250-STARTTLS")
                    if s["tls"]:
                        caps_.append("250-AUTH PLAIN LOGIN XOAUTH2")
                    caps_.append("250 SMTPUTF8")
                    c.sendall(("\r\n".join(caps_) + "\r\n").encode())
                elif cmd == "STARTTLS":
                    say("220 go ahead")
                    c = self.sctx.wrap_socket(c, server_side=True)
                    f = c.makefile("rb")
                    s["tls"] = True
                elif cmd == "AUTH":
                    parts = arg.split(" ", 1)
                    mech = parts[0].upper()
                    if mech == "PLAIN":
                        blob = parts[1] if len(parts) > 1 else (say("334 ") or rd())
                        _, user, pw = base64.b64decode(blob).decode("utf-8").split("\0")
                        s["auth"] = ("PLAIN", user, pw)
                        ok = self.users.get(user) == pw
                    elif mech == "LOGIN":
                        say("334 VXNlcm5hbWU6")
                        user = base64.b64decode(rd()).decode()
                        say("334 UGFzc3dvcmQ6")
                        pw = base64.b64decode(rd()).decode()
                        s["auth"] = ("LOGIN", user, pw)
                        ok = self.users.get(user) == pw
                    elif mech == "XOAUTH2":
                        raw = base64.b64decode(parts[1]).decode()
                        fields = dict(x.split("=", 1) for x in raw.split("\x01") if "=" in x)
                        tok = fields.get("auth", "").replace("Bearer ", "", 1)
                        s["auth"] = ("XOAUTH2", fields.get("user"), tok)
                        ok = (fields.get("user"), tok) in self.tokens
                        if not ok:
                            say("334 " + base64.b64encode(b'{"status":"401","schemes":"Bearer","scope":"https://mail.google.com/"}').decode())
                            rd()   # 客户端按 RFC 7628 回空行
                    else:
                        say("504 unknown mech")
                        continue
                    if ok:
                        authed = True
                        say("235 2.7.0 Accepted")
                    else:
                        say("535 5.7.8 Username and Password not accepted")
                elif cmd == "MAIL":
                    if not authed:
                        say("530 5.7.0 Authentication Required")
                        continue
                    s["mail_from"] = arg.split(":", 1)[1].strip().split(" ")[0].strip("<>")
                    say("250 OK")
                elif cmd == "RCPT":
                    a = arg.split(":", 1)[1].strip().strip("<>")
                    if a in self.reject:
                        say("550 5.1.1 no such user")
                    else:
                        s["rcpts"].append(a)
                        say("250 OK")
                elif cmd == "DATA":
                    say("354 go")
                    buf = []
                    while True:
                        l2 = f.readline()
                        if l2 in (b".\r\n", b".\n", b""):
                            break
                        buf.append(l2[1:] if l2.startswith(b"..") else l2)
                    s["data"] = b"".join(buf)
                    say("250 2.0.0 OK queued")
                elif cmd == "QUIT":
                    say("221 bye")
                    return
                elif cmd in ("RSET", "NOOP"):
                    say("250 OK")
                else:
                    say("502 not implemented")
        except (EOFError, OSError, ssl.SSLError, ValueError):
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    def sent(self):
        return [x for x in self.sessions if x["data"] is not None]


# 假 IMAP 加 LIST / APPEND（存「已发送」）
APPENDED = []


class FakeIMAPSent(FakeIMAP):
    def list(self, directory='""', pattern="*"):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"', b'(\\HasNoChildren \\Sent) "/" "&XfJT0ZAB-"',
                      b'(\\HasNoChildren \\Trash) "/" "Deleted Messages"']

    def append(self, mailbox, flags, date_time, message):
        APPENDED.append({"host": self.host, "box": mailbox, "flags": flags, "raw": message})
        return "OK", [b"APPEND completed"]


# 假 cloud-mail 加 POST /api/email/send
_cm_post_orig = CMHandler.do_POST


def _cm_post(self):
    if self.path != "/api/email/send":
        return _cm_post_orig(self)
    n = int(self.headers.get("Content-Length") or 0)
    body = json.loads(self.rfile.read(n) or b"{}")
    who = self._user()
    if not who:
        return self._j({"code": 401, "message": "身份认证失效，请重新登录"})
    CM.setdefault("sent", []).append(body)
    if CM.get("send_ban"):
        return self._j({"code": 403, "message": "发件功能已被禁用"})
    return self._j({"code": 200, "data": [{"emailId": 900 + len(CM["sent"])}]})


CMHandler.do_POST = _cm_post


def _mkcert(d):
    key, cert = os.path.join(d, "k.pem"), os.path.join(d, "c.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert, key


@unittest.skipIf(shutil.which("openssl") is None, "没有 openssl，生成不了测试证书")
class SendBase(Base):
    @classmethod
    def setUpClass(cls):
        Base.setUpClass()
        cls.tmp = tempfile.mkdtemp(prefix="wb-smtp-")
        cls.cert, cls.key = _mkcert(cls.tmp)
        cls.smtp_ssl = FakeSMTP("ssl", cls.cert, cls.key)
        cls.smtp_tls = FakeSMTP("starttls", cls.cert, cls.key)
        cls.imap2 = patch.object(imaplib, "IMAP4_SSL", FakeIMAPSent)
        cls.imap2.start()

        def resolve(host, port):
            cls.resolved.append((host, port))
            return "127.0.0.1", (cls.smtp_tls.port if port in sender.STARTTLS_PORTS else cls.smtp_ssl.port)

        def ctx():
            return ssl.create_default_context(cafile=cls.cert)
        cls.resolved = []
        cls.p_res = patch.object(sender, "_resolve", side_effect=resolve)
        cls.p_ctx = patch.object(sender, "_ssl_context", side_effect=ctx)
        cls.p_res.start()
        cls.p_ctx.start()

    @classmethod
    def tearDownClass(cls):
        cls.p_res.stop()
        cls.p_ctx.stop()
        cls.imap2.stop()
        cls.smtp_ssl.close()
        cls.smtp_tls.close()
        shutil.rmtree(cls.tmp, True)
        Base.tearDownClass()

    def setUp(self):
        Base.setUp(self)
        self.smtp_ssl.reset()
        self.smtp_tls.reset()
        type(self).resolved[:] = []
        APPENDED[:] = []
        CM.pop("sent", None)
        CM.pop("send_ban", None)
        for d in drafts.all_drafts():
            drafts.delete(d["id"]) if d["status"] != "sending" else None
        try:
            os.remove(os.path.join(store.root(), "drafts.json"))
        except FileNotFoundError:
            pass
        with draftweb._c_lock:
            draftweb._confirms.clear()
        agent_confirm.set_direct(True)   # 2026-12-02 二期：没有授权了，每个用例从总开关开着开始

    def tearDown(self):
        for t in list(sender._appenders):   # 后台存「已发送」的线程跑完再进下一个用例
            t.join(5)
        Base.tearDown(self)

    # ---- helpers ----
    def qq(self, pw="authcode-1", name="QQ"):
        SERVERS.setdefault("imap.qq.com", {})["12345@qq.com"] = new_box(pw)
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "qq", "user": "12345@qq.com",
                                                          "password": pw, "name": name})
        self.assertEqual(st, 200, r)
        return r["account"]

    def seed_mail(self, acct_user="12345@qq.com", host="imap.qq.com", subject="报价确认", body="李四您好，报价 7820"):
        box = SERVERS[host][acct_user]
        put_mail(box, make_mail(subject, ("张三", "zhangsan@example.com"), body))
        aid = next(a["id"] for a in store.accounts() if a["user"] == acct_user)
        self.sync_ok(aid)
        items = self.list_items("&account=" + aid)["items"]
        return next(x for x in items if x["subject"] == subject)

    def oauth_gmail(self, user="boss@gmail.com", token="at-good"):
        a = mail_pack.normalize_account({"kind": "imap", "preset": "gmail", "user": user, "name": "Gmail 工作"}, None, auth="oauth")
        store.put_account(a)
        oauth.save_tokens(a["id"], {"access_token": token, "expires_in": 3600, "refresh_token": "rt-" + a["id"]})
        return a

    def user_draft(self, acct_id, to="lisi@example.com", subject="周报", text="本周进展见附件", **kw):
        body = dict({"account": acct_id, "to": to, "subject": subject, "text": text}, **kw)
        st, r = self.js("POST", "/api/mail/draft/save", body)
        self.assertEqual(st, 200, r)
        return r["draft"]

    def send(self, did, headers=None):
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": did})
        self.assertEqual(st, 200, r)
        c = r["confirm"]
        return c, self.js("POST", "/api/mail/draft/send", {"id": did, "confirm": c["token"]}, headers=headers)

    def parsed(self, sess):
        return email.message_from_bytes(sess["data"], policy=email.policy.default)


# ============================================================== 通道：推断、XOAUTH2、密码、回复头
class ChannelTest(SendBase):
    def test_smtp_target_inference_and_account_fields(self):
        t = sender.smtp_target
        self.assertEqual(t({"kind": "imap", "preset": "gmail", "host": "imap.gmail.com"})[:3], ("smtp.gmail.com", 465, "ssl"))
        self.assertEqual(t({"kind": "imap", "preset": "qq", "host": "imap.qq.com"})[:3], ("smtp.qq.com", 465, "ssl"))
        self.assertEqual(t({"kind": "imap", "preset": "163", "host": "imap.163.com"})[:3], ("smtp.163.com", 465, "ssl"))
        self.assertEqual(t({"kind": "imap", "preset": "126", "host": "imap.126.com"})[:3], ("smtp.126.com", 465, "ssl"))
        self.assertEqual(t({"kind": "imap", "preset": "exmail", "host": "imap.exmail.qq.com"})[:3], ("smtp.exmail.qq.com", 465, "ssl"))
        self.assertEqual(t({"kind": "imap", "preset": "custom", "host": "outlook.office365.com"})[:3], ("smtp.office365.com", 587, "starttls"))
        self.assertEqual(t({"kind": "imap", "preset": "custom", "host": "imap.corp.example.com"})[:3], ("smtp.corp.example.com", 465, "ssl"))
        self.assertEqual(t({"kind": "imap", "preset": "custom", "host": "imap.example.com", "smtp_port": 587})[:3], ("smtp.example.com", 587, "starttls"))
        self.assertEqual(t({"kind": "imap", "preset": "custom", "host": "x", "smtp_host": "mx.example.com", "smtp_port": 25})[:3], ("mx.example.com", 25, "starttls"))
        self.assertEqual(t({"kind": "imap", "auth": "oauth", "preset": "gmail", "smtp_host": "evil.example"})[:3], ("smtp.gmail.com", 465, "ssl"))
        with self.assertRaises(SourceError) as cm:
            t({"kind": "imap", "preset": "custom", "host": "mail.example.com"})
        self.assertIn("发信", cm.exception.msg)
        self.assertTrue(sender.describe({"kind": "cloudmail"})["can_send"])
        self.assertFalse(sender.describe({"kind": "imap", "preset": "custom", "host": "mail.example.com"})["can_send"])
        # 账号表单：可填可空，校验
        a = self.qq()
        self.assertEqual(a["send"]["label"], "smtp.qq.com:465 SSL")
        body = {"id": a["id"], "kind": "imap", "preset": "qq", "user": "12345@qq.com", "name": "QQ"}
        st, r = self.js("POST", "/api/mail/account/save", dict(body, smtp_host="smtp.qq.com", smtp_port=587))
        self.assertEqual(st, 200, r)
        self.assertEqual((r["account"]["smtp_host"], r["account"]["smtp_port"]), ("smtp.qq.com", 587))
        self.assertEqual(r["account"]["send"]["label"], "smtp.qq.com:587 STARTTLS")
        self.assertEqual(self.js("POST", "/api/mail/account/save", dict(body, smtp_host="bad host!"))[0], 400)
        self.assertEqual(self.js("POST", "/api/mail/account/save", dict(body, smtp_port=70000))[0], 400)
        self.assertEqual(self.js("POST", "/api/mail/account/save", dict(body, smtp_port="abc"))[0], 400)
        st, r = self.js("POST", "/api/mail/account/save", dict(body, smtp_host="", smtp_port=0))
        self.assertNotIn("smtp_host", r["account"])
        self.assertEqual(store.get_secret(a["id"]), "authcode-1", "改发信设置不动密码")

    def test_password_login_reply_headers_quote_and_sent_copy(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        m = self.seed_mail()
        raw_mid = store.get_msg(m["id"])["msgid"]
        self.assertTrue(raw_mid.startswith("<"))
        st, r = self.js("GET", "/api/mail/draft/seed?reply_to=" + m["id"])
        self.assertEqual(st, 200, r)
        sd = r["seed"]
        self.assertEqual(sd["subject"], "Re: 报价确认")
        self.assertEqual(sd["to"], "张三 <zhangsan@example.com>")
        self.assertEqual(sd["account"], a["id"])
        self.assertIn("张三 <zhangsan@example.com> 写道：", sd["text"])
        self.assertIn("> 李四您好，报价 7820", sd["text"])
        self.assertEqual(drafts.all_drafts(), [], "预填不写盘")
        # 已经是 Re: 的不再加
        self.assertEqual(drafts.re_subject("Re: x"), "Re: x")
        self.assertEqual(drafts.re_subject("回复：报价"), "回复：报价")
        self.assertEqual(drafts.re_subject(""), "Re: （无主题）")
        d = self.user_draft(a["id"], to=sd["to"], cc="lisi@example.com, 张三 <zhangsan@example.com>", subject=sd["subject"],
                            text="收到，谢谢张三。\n" + sd["text"], reply_to=m["id"])
        self.assertTrue(d["is_reply"])
        self.assertEqual(d["cc"], "lisi@example.com, 张三 <zhangsan@example.com>")
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(c["from"], "12345@qq.com")
        self.assertEqual(c["to"], "张三 <zhangsan@example.com>")
        self.assertEqual(c["subject"], "Re: 报价确认")
        self.assertEqual(c["via"], "smtp.qq.com:465 SSL")
        self.assertEqual(r["draft"]["status"], "sent")
        self.assertTrue(r["draft"]["sent_at"])
        ss = self.smtp_ssl.sent()
        self.assertEqual(len(ss), 1)
        s = ss[0]
        self.assertTrue(s["tls"])
        self.assertEqual(s["auth"], ("PLAIN", "12345@qq.com", "authcode-1"))
        self.assertEqual(s["mail_from"], "12345@qq.com")
        self.assertEqual(sorted(s["rcpts"]), ["lisi@example.com", "zhangsan@example.com"], "收件人 + 抄送，重复的只发一次")
        msg = self.parsed(s)
        self.assertEqual(msg["In-Reply-To"], raw_mid)
        self.assertEqual(msg["References"], raw_mid)
        self.assertEqual(str(msg["Subject"]), "Re: 报价确认")
        self.assertEqual(msg["From"], "12345@qq.com")
        self.assertIn("zhangsan@example.com", str(msg["To"]))
        self.assertIn("lisi@example.com", str(msg["Cc"]))
        self.assertIsNone(msg["Bcc"])
        self.assertTrue(msg["Message-ID"].endswith("@qq.com>"))
        body = msg.get_content()
        self.assertIn("收到，谢谢张三。", body)
        self.assertIn("> 李四您好", body)
        self.assertEqual(self.resolved[-1], ("smtp.qq.com", 465))
        # 非 Gmail：后台 APPEND 到「已发送」（\Sent 特殊用途的 &XfJT0ZAB- = 已发送）
        for t in list(sender._appenders):
            t.join(5)
        self.assertEqual(len(APPENDED), 1)
        self.assertEqual(APPENDED[0]["box"], '"&XfJT0ZAB-"')
        self.assertEqual(APPENDED[0]["flags"], "(\\Seen)")
        self.assertIn(b"In-Reply-To: " + raw_mid.encode(), APPENDED[0]["raw"])
        # 发完不能再改、不能再发
        self.assertEqual(self.js("POST", "/api/mail/draft/save", {"id": d["id"], "text": "x"})[0], 409)
        self.assertEqual(self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})[0], 409)

    def test_starttls_587_and_append_failure_only_logs(self):
        a = self.qq()
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "imap", "preset": "qq", "user": "12345@qq.com",
                                                          "name": "QQ", "smtp_port": 587})
        self.smtp_tls.users["12345@qq.com"] = "authcode-1"
        d = self.user_draft(a["id"])
        with patch.object(FakeIMAPSent, "append", side_effect=imaplib.IMAP4.error(b"NO quota")):
            c, (st, r) = self.send(d["id"])
            for t in list(sender._appenders):
                t.join(5)
        self.assertEqual(st, 200, r)
        self.assertEqual(c["via"], "smtp.qq.com:587 STARTTLS")
        s = self.smtp_tls.sent()[0]
        self.assertTrue(s["tls"], "587 先 STARTTLS 再登录")
        self.assertEqual(s["auth"][0], "PLAIN")
        self.assertEqual(r["draft"]["status"], "sent", "存「已发送」失败不影响发送结果")
        # 没有 STARTTLS 的服务器：不明文发密码
        with patch.object(self.smtp_tls, "mode", "plain"):
            d2 = self.user_draft(a["id"], subject="二")
            c, (st, r) = self.send(d2["id"])
        self.assertEqual(st, 400, r)
        self.assertIn("STARTTLS", r["msg"])
        self.assertEqual(r["draft"]["status"], "failed")

    def test_xoauth2_gmail_retry_and_reauth(self):
        a = self.oauth_gmail()
        self.smtp_ssl.tokens.add(("boss@gmail.com", "at-good"))
        d = self.user_draft(a["id"], subject="Hello")
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(c["via"], "smtp.gmail.com:465 SSL")
        s = self.smtp_ssl.sent()[0]
        self.assertEqual(s["auth"], ("XOAUTH2", "boss@gmail.com", "at-good"))
        self.assertEqual(self.resolved[-1], ("smtp.gmail.com", 465))
        for t in list(sender._appenders):
            t.join(5)
        self.assertEqual(APPENDED, [], "Gmail 服务器自己存已发送，不 APPEND")
        # 令牌刚失效：第一次被拒 -> 强制刷新后重连再试
        calls = []

        def fake_tok(aid, force=False):
            calls.append(force)
            return "at-good" if force else "at-stale"
        with patch.object(oauth, "access_token", side_effect=fake_tok):
            d2 = self.user_draft(a["id"], subject="二")
            c, (st, r) = self.send(d2["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(calls, [False, True])
        self.assertEqual([x["auth"][2] for x in self.smtp_ssl.sessions[-2:]], ["at-stale", "at-good"])
        # 一直被拒 -> reauth（中文提示重新登录），草稿 failed
        with patch.object(oauth, "access_token", return_value="at-revoked"):
            d3 = self.user_draft(a["id"], subject="三")
            c, (st, r) = self.send(d3["id"])
        self.assertEqual(st, 400, r)
        self.assertEqual(r["kind"], "reauth")
        self.assertIn("重新登录", r["msg"])
        self.assertEqual(r["draft"]["status"], "failed")
        self.assertIn("重新登录", drafts.get(d3["id"])["error"])
        # refresh token 失效（invalid_grant）-> reauth，不连 SMTP 也说清楚
        with patch.object(oauth, "access_token", side_effect=SourceError("reauth", "Google 登录已失效，请点「重新登录」")):
            d4 = self.user_draft(a["id"], subject="四")
            c, (st, r) = self.send(d4["id"])
        self.assertEqual((st, r["kind"]), (400, "reauth"))
        out = json.dumps(r, ensure_ascii=False)
        self.assertNotIn("at-good", out)
        self.assertNotIn("rt-", out)

    def test_cloudmail_send_and_business_refusal(self):
        CM["users"]["me@cm.example"] = {"pw": "cmpw"}
        T.cm_mail(11, "合作意向")
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                          "password": "cmpw", "name": "公司"})
        a = r["account"]
        self.assertTrue(a["send"]["can_send"])
        self.sync_ok(a["id"])
        m = self.list_items("&account=" + a["id"])["items"][0]
        sd = self.js("GET", "/api/mail/draft/seed?reply_to=" + m["id"])[1]["seed"]
        d = self.user_draft(a["id"], to=sd["to"], subject=sd["subject"], text="好的 <b>收到</b>\n" + sd["text"], reply_to=m["id"])
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(r["sent_copy"], "cloudmail")
        b = CM["sent"][-1]
        self.assertEqual(b["accountId"], 1)
        self.assertEqual(b["receiveEmail"], ["ceo@partner.cn"])
        self.assertEqual((b["sendType"], b["emailId"]), ("reply", 11), "回复：cloud-mail 按 emailId 补 In-Reply-To")
        self.assertEqual(b["subject"], "Re: 合作意向")
        self.assertIn("&lt;b&gt;收到&lt;/b&gt;", b["content"], "HTML 正文是转义后的纯文本")
        self.assertTrue(b["text"].startswith("好的 <b>收到</b>"))
        logins = CM["logins"]
        CM["send_ban"] = True
        d2 = self.user_draft(a["id"], to="x@y.cn", subject="二")
        c, (st, r) = self.send(d2["id"])
        self.assertEqual(st, 400, r)
        self.assertIn("cloud-mail 拒绝发信：发件功能已被禁用", r["msg"])
        self.assertEqual(CM["logins"], logins, "403 是业务拒绝，不当令牌过期去重登")
        self.assertEqual(len(CM["sent"]), 2, "不重发")


# ============================================================== 发送前必须确认、Agent 不能发
class ConfirmTest(SendBase):
    def test_send_requires_fresh_confirm(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        d = self.user_draft(a["id"])
        P = "/api/mail/draft/send"
        st, r = self.js("POST", P, {"id": d["id"]})
        self.assertEqual((st, r.get("code")), (409, "need_confirm"))
        self.assertEqual(self.js("POST", P, {"id": d["id"], "confirm": "guess"})[0], 409)
        self.assertEqual(self.js("POST", P, {"id": d["id"], "confirm": ["x"]})[0], 409)
        # 别的会话拿到的确认码不能用
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})
        tok = r["confirm"]["token"]
        other = "mail-test-other-session"
        T.app._SESSIONS[other] = 4_000_000_000
        try:
            st, r = self.js("POST", P, {"id": d["id"], "confirm": tok}, headers={"Cookie": "wb_sess=" + other})
            self.assertEqual(st, 409)
        finally:
            T.app._SESSIONS.pop(other, None)
        self.assertEqual(self.js("POST", P, {"id": d["id"], "confirm": tok})[0], 409, "确认码只能用一次（上面被别的会话消耗了）")
        # 确认之后草稿又被改了：作废
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})
        tok = r["confirm"]["token"]
        self.js("POST", "/api/mail/draft/save", {"id": d["id"], "to": "evil@x.cn"})
        st, r = self.js("POST", P, {"id": d["id"], "confirm": tok})
        self.assertEqual(st, 409)
        self.assertIn("又被改过", r["msg"])
        # 确认码对应别的草稿：不行
        d2 = self.user_draft(a["id"], subject="另一封")
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d2["id"]})
        self.assertEqual(self.js("POST", P, {"id": d["id"], "confirm": r["confirm"]["token"]})[0], 409)
        # 过期
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})
        with draftweb._c_lock:
            draftweb._confirms[r["confirm"]["token"]]["exp"] = time.time() - 1
        self.assertEqual(self.js("POST", P, {"id": d["id"], "confirm": r["confirm"]["token"]})[0], 409)
        self.assertEqual(self.smtp_ssl.sent(), [], "以上都没发出去")
        self.assertEqual(drafts.get(d["id"])["status"], "draft")
        # 正常确认：发出
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(c["to"], "evil@x.cn", "确认框里显示的就是最后要发的收件人")
        self.assertEqual(self.smtp_ssl.sent()[0]["rcpts"], ["evil@x.cn"])
        # 没选账号 / 没收件人 / 账号不能发：prepare 就拦
        d3 = self.user_draft("", to="", subject="空")
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d3["id"]})
        self.assertEqual(st, 400)
        self.assertIn("发件账号", r["msg"])

    def test_agent_and_plugins_have_no_send(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        tools = {c["name"]: c for c in caps.api_list()["capabilities"]}
        mail_caps = {n: c for n, c in tools.items() if c["provider"] == "mail" or n.startswith("mail.")}
        self.assertNotIn("mail.send", tools)
        self.assertEqual([n for n in mail_caps if "send" in n], [], "邮箱没有任何发送能力")
        self.assertEqual(mail_caps["mail.draft_save"]["mode"], "write")
        self.assertTrue(mail_caps["mail.draft_save"]["undoable"])        # 能撤销：Agent 直接存草稿（2026-12-02 二期，原来要授权）
        self.assertEqual(mail_caps["mail.drafts"]["mode"], "read")
        for n in ("mail.send", "mail.draft_send", "mail.draft.send"):
            self.assertEqual(caps.call("agent:" + self.aid, n, {"id": "d000000000000"})[0], 404, n)
        # Agent 令牌访问浏览器的发送接口：没有会话 = 401
        d = self.user_draft(a["id"])
        tok = chat_mod.agent_tokens()[self.aid]
        for path in ("/api/mail/draft/prepare", "/api/mail/draft/send"):
            st, _, _ = self.req("POST", path, {"id": d["id"]}, auth=False, headers={"Authorization": "Bearer " + tok})
            self.assertEqual(st, 401, path)
        # Agent 接口里也没有：/api/agent/plugins/call 找不到发送能力；/api/agent/mail/* 不存在
        st, r = self.js("POST", "/api/agent/plugins/call", {"capability": "mail.draft_send", "params": {"id": d["id"]}},
                        auth=False, xwb=False, headers={"Authorization": "Bearer " + tok})
        self.assertEqual(st, 404, r)
        st, _, _ = self.req("POST", "/api/agent/mail/draft/send", {"id": d["id"]}, auth=False, xwb=False,
                            headers={"Authorization": "Bearer " + tok})
        self.assertEqual(st, 404)
        self.assertEqual(self.smtp_ssl.sessions, [], "一个 SMTP 连接都没有")
        # 能力 schema 里也碰不到状态：传 status 是不认识的参数
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", {"id": d["id"], "status": "sent"})
        self.assertEqual(code, 400)
        self.assertEqual(drafts.get(d["id"])["status"], "draft")


# ============================================================== 权限：未授权 403、审计、隐私闸门、只能改自己的
class PermissionTest(SendBase):
    def test_grant_gate_audit_and_ownership(self):
        """2026-12-02 二期：原「未授权 403」→ Agent 不用授权（草稿能撤销），总开关关着时进待确认；别的插件 / 包一律 403 cross_write；
        隐私闸门、审计、只能改自己的照旧。"""
        a = self.qq()
        m = self.seed_mail()
        args = {"reply_to": m["id"], "text": "张三好，报价收到，我们内部确认后周五前回复您。"}
        agent_confirm.set_direct(False)
        try:
            code, out = caps.call("agent:" + self.aid, "mail.draft_save", args)
            self.assertEqual(code, 202, out)
            self.assertEqual(drafts.all_drafts(), [], "等确认时一封都不存")
            agent_confirm.decide(out["confirm_id"], "deny")
        finally:
            agent_confirm.set_direct(True)
        self.assertEqual(caps.call("plugin:visit_log", "mail.draft_save", args)[1].get("error"), "cross_write", "插件一律 403")
        self.assertEqual(caps.call("pack:files", "mail.draft_save", args)[1].get("error"), "cross_write")
        with open(os.path.join(T._WB_TEST_STATE, "data", "plugin_calls.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertRegex(log, r"plugin:visit_log cap mail\.draft_save -> 403 \d+ms cross_write")
        self.assertIn("confirm-ask mail.draft_save", log)
        self.assertNotIn("7820", log)
        self.assertEqual(drafts.all_drafts(), [])
        # 不用授权，但还要能读这封（隐私闸门）
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", args)
        self.assertEqual(code, 403)
        self.assertIn("隐私", out["msg"])
        self.assertRegex(_log_text(), r"agent:%s cap mail\.draft_save -> 403 \d+ms forbidden" % self.aid)
        res = handoff_mod.handoff("mail", self.aid, "帮我回", [{"type": "mail", "id": m["id"], "name": "x"}])
        self.assertTrue(res["ok"])
        last = chat_mod.chat_load(self.aid)[-1]["text"]
        self.assertIn("mail.draft_save", last, "交给 Agent 的说明里教它建草稿")
        self.assertIn("不能发信", last)
        before = len(chat_mod.chat_load(wbconfig.notify_agent()))
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", args)
        self.assertEqual(code, 200, out)
        did = out["draft"]["id"]
        self.assertIn("没有发出", out["note"])
        self.assertEqual(out["draft"]["subject"], "Re: 报价确认")
        d = drafts.get(did)
        self.assertEqual((d["source"], d["by"], d["status"]), ("agent", "agent:" + self.aid, "draft"))
        self.assertTrue(d["text"].startswith("张三好"))
        self.assertIn("> 李四您好", d["text"], "自动加引用")
        self.assertEqual(d["to"], [{"name": "张三", "addr": "zhangsan@example.com"}])
        self.assertTrue(d["in_reply_to"].startswith("<"))
        self.assertEqual(d["account"], a["id"])
        self.assertEqual(self.smtp_ssl.sessions, [], "建草稿不发信")
        # 提醒用户去确认（工作台消息）
        notes = [x for x in chat_mod.chat_load(wbconfig.notify_agent())[before:] if "起草了一封邮件" in (x.get("text") or "")]
        self.assertEqual(len(notes), 1)
        self.assertIn("box=drafts&draft=" + did, notes[0]["text"])
        # 首页卡片、草稿 chip 计数
        card = mail_pack.home_card()
        self.assertIn("1 封 Agent 草稿待确认", card["note"])
        self.assertEqual(card["actions"][-1]["url"], "/?mode=mail&box=drafts")
        self.assertLessEqual(len(card["actions"]), 2)
        st, r = self.js("GET", "/api/mail/drafts")
        self.assertEqual(r["counts"]["agent_pending"], 1)
        self.assertEqual(r["items"][0]["by_name"], chat_mod.agent_name(self.aid))
        self.assertNotIn("text", r["items"][0], "列表不带正文")
        # 只能改自己建的
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", {"id": did, "text": "改一下"})
        self.assertEqual(code, 200, out)
        self.assertEqual(drafts.get(did)["rev"], 2)
        self.assertEqual(caps.call("agent:" + self.aid2, "mail.draft_save", {"id": did, "text": "我来改"})[0], 403)
        ud = self.user_draft(a["id"])
        self.assertEqual(caps.call("agent:" + self.aid, "mail.draft_save", {"id": ud["id"], "text": "x"})[0], 403, "用户的草稿 Agent 不能改")
        code, out = caps.call("agent:" + self.aid, "mail.drafts", {})
        self.assertEqual([x["id"] for x in out["drafts"]], [did], "mail.drafts 只列自己的")
        self.assertEqual(caps.call("agent:" + self.aid2, "mail.drafts", {})[1]["drafts"], [])
        # 不是回复的新信：要账号（只有一个账号时默认它）、要正文
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", {"to": "lisi@example.com", "subject": "会议", "text": "明早 9 点开会"})
        self.assertEqual(code, 200, out)
        self.assertEqual(drafts.get(out["draft"]["id"])["account"], a["id"])
        self.assertEqual(caps.call("agent:" + self.aid, "mail.draft_save", {"to": "lisi@example.com", "text": " "})[0], 400)
        # 用户发出后，Agent 再改 409
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        c, (st, r) = self.send(did)
        self.assertEqual(st, 200, r)
        self.assertEqual(caps.call("agent:" + self.aid, "mail.draft_save", {"id": did, "text": "再改"})[0], 409)
        code, out = caps.call("agent:" + self.aid, "mail.drafts", {})
        self.assertEqual({x["id"]: x["status"] for x in out["drafts"]}[did], "sent")
        # 已发送的草稿：照旧 409（第二道保险在包自己这里）
        self.assertEqual(caps.call("agent:" + self.aid, "mail.draft_save", {"id": did, "text": "x"})[0], 409)


# ============================================================== 上限、失败状态
class LimitsAndFailuresTest(SendBase):
    def test_limits(self):
        a = self.qq()
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "a@b.cn", "subject": "s", "text": "字" * (drafts.TEXT_MAX + 1)})
        self.assertEqual(st, 413)
        self.assertIn("最多", r["msg"])
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": ",".join("u%d@b.cn" % i for i in range(21)), "text": "x"})
        self.assertEqual(st, 400)
        self.assertIn("最多 20", r["msg"])
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "not-an-address", "text": "x"})
        self.assertEqual(st, 400)
        self.assertIn("收件人", r["msg"])
        self.assertEqual(self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "a@b.cn", "subject": "长" * 301})[0], 413)
        self.assertEqual(self.js("POST", "/api/mail/draft/save", {"account": "a00000000", "to": "a@b.cn"})[0], 400)
        st, _, _ = self.req("POST", "/api/mail/draft/save", b'{"text":"' + b"x" * (70 * 1024) + b'"}',
                            headers={"Content-Type": "application/json"})
        self.assertEqual(st, 413, "内核 64KB 上限")
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", {"to": "a@b.cn", "text": "x" * (drafts.TEXT_MAX + 1)})
        self.assertEqual(code, 400, "schema 拦超长")
        with patch.object(drafts, "DAILY_MAX", 2):
            for i in range(2):
                self.assertEqual(caps.call("agent:" + self.aid, "mail.draft_save", {"to": "a@b.cn", "text": "x%d" % i})[0], 200)
            code, out = caps.call("agent:" + self.aid, "mail.draft_save", {"to": "a@b.cn", "text": "x9"})
            self.assertEqual(code, 429)
            self.assertIn("每天上限", out["msg"])
            self.user_draft(a["id"])   # 用户不受每天限额
        with patch.object(drafts, "DRAFTS_MAX", 3):
            st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "a@b.cn", "text": "满了吗"})
            self.assertEqual(st, 409)
            self.assertIn("上限", r["msg"])
        # 已发送的超过 SENT_KEEP 从最旧的删
        with drafts._Tx() as rows:
            for x in rows:
                x["status"], x["sent_at"] = "sent", int(time.time()) - 100
        with patch.object(drafts, "SENT_KEEP", 1), patch.object(drafts, "DRAFTS_MAX", 4):
            d = self.user_draft(a["id"], subject="新")
        self.assertEqual(len(drafts.all_drafts()), 2)
        self.assertIn(d["id"], [x["id"] for x in drafts.all_drafts()])
        p = os.path.join(store.root(), "drafts.json")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        from wbcore import backup
        self.assertEqual(dict(backup._pack_decls()).get("data/mail/drafts.json"), "plugins")

    def test_failure_states_and_chinese_errors(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "other-code"
        d = self.user_draft(a["id"])
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 400, r)
        self.assertEqual(r["kind"], "auth")
        self.assertIn("授权码", r["msg"])
        self.assertEqual(r["draft"]["status"], "failed")
        self.assertNotIn("authcode-1", json.dumps(r, ensure_ascii=False))
        # 失败的可以改，改了回到草稿；再发
        st, r = self.js("POST", "/api/mail/draft/save", {"id": d["id"], "subject": "周报（改）"})
        self.assertEqual(r["draft"]["status"], "draft")
        self.assertEqual(r["draft"]["error"], "")
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        self.smtp_ssl.reject.add("lisi@example.com")
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 502, r)
        self.assertIn("拒收", r["msg"])
        self.assertEqual(drafts.get(d["id"])["status"], "failed")
        # 超时
        self.smtp_ssl.reject.clear()
        self.smtp_ssl.hang = True
        with patch.object(sender, "TIMEOUT", 0.6):
            c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 502, r)
        self.assertEqual(r["kind"], "timeout")
        self.assertIn("超时", r["msg"])
        self.smtp_ssl.hang = False
        # 连不上
        with patch.object(sender, "_resolve", return_value=("127.0.0.1", 1)):
            c, (st, r) = self.send(d["id"])
        self.assertEqual((st, r["kind"]), (502, "network"))
        self.assertIn("连不上", r["msg"])
        # 进程中途退出留下的「发送中」：超过 5 分钟当失败（提示去已发送核对）
        with drafts._Tx() as rows:
            x = next(x for x in rows if x["id"] == d["id"])
            x["status"], x["updated"] = "sending", int(time.time()) - 600
        self.assertEqual(drafts.get(d["id"])["status"], "failed")
        self.assertIn("已发送", drafts.get(d["id"])["error"])
        # 发送中的不能删、不能再发
        with drafts._Tx() as rows:
            x = next(x for x in rows if x["id"] == d["id"])
            x["status"], x["updated"] = "sending", int(time.time())
        self.assertEqual(self.js("POST", "/api/mail/draft/delete", {"id": d["id"]})[0], 409)
        self.assertEqual(self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})[0], 409)
        # 删账号：没发的草稿留着、发件账号清空
        with drafts._Tx() as rows:
            next(x for x in rows if x["id"] == d["id"])["status"] = "draft"
        self.js("POST", "/api/mail/account/delete", {"id": a["id"]})
        self.assertEqual(drafts.get(d["id"])["account"], "")
        st, r = self.js("GET", "/api/mail/draft?id=" + d["id"])
        self.assertFalse(r["draft"]["can_send"])

    def test_routes_auth(self):
        posts = ("/api/mail/draft/save", "/api/mail/draft/delete", "/api/mail/draft/prepare", "/api/mail/draft/send")
        for path in posts:
            self.assertEqual(self.req("POST", path, {}, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, {}, xwb=False)[0], 403, path)
            self.assertEqual(self.req("POST", path, {}, headers={"Origin": "https://evil.example"})[0], 403, path)
            self.assertEqual(self.req("POST", path, {}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403, path)
            self.assertEqual(self.req("POST", path, b"x" * (70 * 1024), headers={"Content-Type": "application/json"})[0], 413, path)
        for path in ("/api/mail/drafts", "/api/mail/draft?id=d000000000000", "/api/mail/draft/seed?reply_to=m" + "0" * 23):
            self.assertEqual(self.req("GET", path, auth=False)[0], 401, path)
            self.assertEqual(self.req("GET", path, xwb=False)[0], 403, path)
        self.assertEqual(self.js("GET", "/api/mail/draft?id=../x")[0], 404)
        self.assertEqual(self.js("GET", "/api/mail/drafts?status=bogus")[0], 400)

    def test_util_helpers_and_asset_version(self):
        p = wbutil.parse_addr_list
        self.assertEqual(p('张三 <zhangsan@example.com>, a@b.com; A@B.com\nx@y.org，'),
                         [("张三", "zhangsan@example.com"), ("", "a@b.com"), ("", "x@y.org")])
        self.assertEqual(p('"Wang, Li" <w@x.cn>'), [("Wang, Li", "w@x.cn")])
        self.assertEqual(p(["a@b.cn", "c@d.cn"]), [("", "a@b.cn"), ("", "c@d.cn")])
        self.assertEqual(p(""), [])
        for bad in ("abc", "a@b", "a@b.cn, bad", 5):
            with self.assertRaises(ValueError):
                p(bad)
        self.assertTrue(wbutil.same_origin({"Host": "x.cn", "Origin": "https://x.cn"}))
        self.assertFalse(wbutil.same_origin({"Host": "x.cn", "Origin": "https://evil.cn"}))
        self.assertFalse(wbutil.same_origin({"Host": "x.cn", "Sec-Fetch-Site": "same-site"}))
        self.assertEqual(views.ASSET_VER, "20261203tc1")
        st, hd, raw = self.req("GET", "/?mode=mail&_wb_player_frame=1", xwb=False)
        html = raw.decode("utf-8")
        for k in ("wbmDraftChip", "wbmRdReply", "wbmRdDraft", "wbmDfMask", "wbmSdMask", "/static/mail.js?v=20261203tc1"):
            self.assertIn(k, html)


# ============================================================== 手机 / 桌面截图：草稿弹窗、发送确认
@unittest.skipIf(sync_playwright is None, "没有 playwright")
class DraftBrowserTest(SendBase):
    def test_draft_dialog_screenshots(self):
        os.makedirs(SHOTS, exist_ok=True)
        self.qq(name="QQ 邮箱")
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        m = self.seed_mail(subject="报价确认（12 月）", body="李四您好：\n附件是 12 月报价，样品 A 7820 元，请确认。\n张三")
        store.save_settings({"agent_read": True})
        code, out = caps.call("agent:" + self.aid, "mail.draft_save", {"reply_to": m["id"], "text":
                              "张三您好：\n\n报价收到，谢谢。样品 A 7820 元我们内部确认后，周五前给您答复；如需调整数量我再联系您。\n\n李四"})
        self.assertEqual(code, 200, out)
        did = out["draft"]["id"]
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        with sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):   # 手机那轮会真的发出
                ctx = br.new_context(viewport=vp, device_scale_factor=2 if name == "mobile" else 1)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto("http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1" % self.port)
                pg.wait_for_selector(".wbm-row", timeout=10000)
                pg.wait_for_function("document.getElementById('wbmDraftN').textContent === '1'", timeout=5000)
                # 草稿 chip -> 列表里标出 Agent 起草
                pg.locator("#wbmDraftChip").click()
                pg.wait_for_selector(".wbm-drow", timeout=5000)
                self.assertEqual(pg.locator(".wbm-drow .wbm-tag.ag").count(), 1)
                pg.screenshot(path=os.path.join(SHOTS, "send-%s-drafts.png" % name))
                pg.locator(".wbm-drow").first.click()
                pg.wait_for_selector("#wbmDfMask.open", timeout=5000)
                pg.wait_for_timeout(600)
                self.assertEqual(pg.locator("#wbmDfSubj").input_value(), "Re: 报价确认（12 月）")
                self.assertIn("zhangsan@example.com", pg.locator("#wbmDfTo").input_value())
                self.assertIn("> 李四您好", pg.locator("#wbmDfText").input_value())
                over = pg.evaluate("(function(){var d=document.querySelector('#wbmDfMask .wbm-dlg');"
                                   "return d.scrollWidth>d.clientWidth+1||d.getBoundingClientRect().right>innerWidth+1;})()")
                self.assertFalse(over, "草稿弹窗不能横向溢出")
                pg.screenshot(path=os.path.join(SHOTS, "send-%s-draft-dialog.png" % name))
                # 发送 -> 确认框列出发件账号、收件人、主题；这时还没发
                pg.locator("#wbmDfSend").click()
                pg.wait_for_selector("#wbmSdMask.open", timeout=5000)
                pg.wait_for_timeout(600)
                txt = pg.locator("#wbmSdBody").inner_text()
                self.assertIn("12345@qq.com", txt)
                self.assertIn("zhangsan@example.com", txt)
                self.assertIn("Re: 报价确认", txt)
                self.assertIn("起草的", txt)
                self.assertEqual(self.smtp_ssl.sent(), [], "确认前没发")
                pg.screenshot(path=os.path.join(SHOTS, "send-%s-confirm.png" % name))
                if name == "mobile":
                    pg.locator("#wbmSdOk").click()
                    pg.wait_for_function("!document.getElementById('wbmSdMask').classList.contains('open')", timeout=10000)
                    pg.wait_for_timeout(500)
                    self.assertEqual(len(self.smtp_ssl.sent()), 1)
                    self.assertEqual(drafts.get(did)["status"], "sent")
                    # 读信弹窗里的「回复」「让 Agent 起草」
                    pg.locator("#wbmDraftChip").click()
                    pg.wait_for_selector(".wbm-row:not(.wbm-drow)", timeout=5000)
                    pg.locator(".wbm-row", has_text="报价确认").first.click()
                    pg.wait_for_selector("#wbmRdMask.open", timeout=5000)
                    pg.wait_for_timeout(500)
                    self.assertTrue(pg.locator("#wbmRdReply").is_visible())
                    self.assertTrue(pg.locator("#wbmRdDraft").is_visible())
                    pg.screenshot(path=os.path.join(SHOTS, "send-mobile-read-actions.png"))
                    pg.locator("#wbmRdReply").click()
                    pg.wait_for_selector("#wbmDfMask.open", timeout=5000)
                    pg.wait_for_timeout(500)
                    self.assertEqual(pg.locator("#wbmDfTitle").inner_text(), "回复")
                    self.assertTrue(pg.locator("#wbmDfDel").is_hidden(), "还没存的回复没有删除")
                    pg.screenshot(path=os.path.join(SHOTS, "send-mobile-reply.png"))
                self.assertEqual(errs, [], errs)
                ctx.close()
            br.close()


if __name__ == "__main__":
    unittest.main()
