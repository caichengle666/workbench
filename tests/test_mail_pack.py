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
import email.utils
import http.client
import imaplib
import json
import os
import socket
import stat
import threading
import time
import unittest
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import app
from wbcore import chat as chat_mod
from wbcore import search as search_mod
from wbcore.plugins import capabilities as caps
from wbcore.plugins import events as events_mod
from wbcore.plugins import handoff as handoff_mod
from wbcore.plugins import packs as ext
from packs.mail import mime, pack as mail_pack, sanitize, store, sync, views
from packs.mail import realtime as mail_realtime
from packs.mail.sources import cloudmail as cm_src
from packs.mail.sources import imap as imap_src

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

SHOTS = os.environ.get("MAIL_SHOTS", "/workspace/work/mail-shots")
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ============================================================== 假 IMAP 服务器（替换 imaplib.IMAP4_SSL）
SERVERS = {}     # host -> {user: box}


def new_box(pw, uv=7):
    return {"pw": pw, "uv": uv, "next": 1, "msgs": {}, "logins": 0}


def put_mail(box, raw, seen=False, idate=None):
    uid = box["next"]
    box["next"] += 1
    box["msgs"][uid] = {"raw": raw, "flags": {b"\\Seen"} if seen else set(), "idate": idate or time.time()}
    return uid


def make_mail(subject="你好", frm=("张三", "wang@example.com"), body="正文", html=None, att=None, charset="utf-8",
              date=None, inline_img=False):
    m = MIMEMultipart("mixed")
    m["Subject"] = Header(subject, charset).encode()
    m["From"] = email.utils.formataddr((str(Header(frm[0], charset).encode()), frm[1]))
    m["To"] = "boss@gmail.com"
    m["Date"] = email.utils.formatdate(date or time.time(), localtime=True)
    m["Message-ID"] = email.utils.make_msgid()
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(body.encode(charset), "plain", charset))
    if html:
        if inline_img:
            rel = MIMEMultipart("related")
            rel.attach(MIMEText(html, "html", "utf-8"))
            img = MIMEImage(b"\x89PNG\r\n\x1a\n" + b"\0" * 40, "png")
            img["Content-ID"] = "<logo1>"
            img.add_header("Content-Disposition", "inline")
            rel.attach(img)
            alt.attach(rel)
        else:
            alt.attach(MIMEText(html, "html", "utf-8"))
    m.attach(alt)
    if att:
        name, data = att
        a = MIMEApplication(data, "octet-stream")
        a.add_header("Content-Disposition", "attachment", filename=("utf-8", "", name))
        m.attach(a)
    return m.as_bytes()


class FakeIMAP(object):
    log = []

    def __init__(self, host="", port=993, ssl_context=None, timeout=None, **kw):
        if host not in SERVERS:
            raise socket.gaierror(-2, "Name or service not known")
        self.host, self.port = host, port
        self.capabilities = ("IMAP4REV1", "ID", "AUTH=PLAIN")
        self.box = None
        self.readonly = True
        self._resp = {}
        FakeIMAP.log.append(("connect", host))

    def login(self, user, pw):
        box = SERVERS[self.host].get(user)
        FakeIMAP.log.append(("login", self.host, user))
        if not box or box["pw"] != pw:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        box["logins"] += 1
        self.box = box
        return "OK", [b"Logged in"]

    def _simple_command(self, name, *args):
        FakeIMAP.log.append(("cmd", name))
        return "OK", [b""]

    def select(self, folder="INBOX", readonly=False):
        self.readonly = readonly
        b = self.box
        self._resp = {"UIDVALIDITY": [str(b["uv"]).encode()], "UIDNEXT": [str(b["next"]).encode()],
                      "EXISTS": [str(len(b["msgs"])).encode()]}
        return "OK", [str(len(b["msgs"])).encode()]

    def response(self, code):
        return code, self._resp.pop(code, [None])

    def status(self, folder, what):
        return "OK", [b'"INBOX" (UIDVALIDITY %d)' % self.box["uv"]]

    def _search(self, crit):
        uids = sorted(self.box["msgs"])
        out = set(uids)
        i = 0
        while i < len(crit):
            c = crit[i].upper() if isinstance(crit[i], str) else crit[i]
            if c == "SINCE":
                d, mo, y = crit[i + 1].split("-")
                t0 = time.mktime((int(y), MON.index(mo) + 1, int(d), 0, 0, 0, 0, 0, -1))
                out &= {u for u in uids if self.box["msgs"][u]["idate"] >= t0 - 86400}
                i += 2
            elif c == "UID":
                a, b = crit[i + 1].split(":")
                lo = int(a)
                hit = {u for u in uids if u >= lo}
                if b == "*" and not hit and uids:   # RFC 3501：n:* 在 n 大于最大 UID 时也返回最大的那个
                    hit = {uids[-1]}
                out &= hit
                i += 2
            elif c == "UNSEEN":
                out &= {u for u in uids if b"\\Seen" not in self.box["msgs"][u]["flags"]}
                i += 1
            else:
                i += 1
        return sorted(out)

    def uid(self, cmd, *args):
        cmd = cmd.upper()
        if cmd == "SEARCH":
            return "OK", [" ".join(str(u) for u in self._search(list(args[1:]))).encode()]
        if cmd == "FETCH":
            uids = [int(x) for x in args[0].split(",")]
            items = args[1]
            out = []
            order = sorted(self.box["msgs"])
            for u in uids:
                m = self.box["msgs"].get(u)
                if not m:
                    continue
                seq = order.index(u) + 1
                t = time.localtime(m["idate"])
                idate = '%02d-%s-%04d %02d:%02d:%02d +0800' % (t.tm_mday, MON[t.tm_mon - 1], t.tm_year, t.tm_hour, t.tm_min, t.tm_sec)
                head = b'%d (UID %d FLAGS (%s) RFC822.SIZE %d INTERNALDATE "%s"' % (
                    seq, u, b" ".join(sorted(m["flags"])), len(m["raw"]), idate.encode())
                if "BODY.PEEK[]" in items:
                    out.append((head + b" BODY[] {%d}" % len(m["raw"]), m["raw"]))
                    out.append(b")")
                elif "BODY.PEEK[HEADER]" in items:
                    hdr = m["raw"].split(b"\n\n", 1)[0] if b"\r\n\r\n" not in m["raw"] else m["raw"].split(b"\r\n\r\n", 1)[0]
                    out.append((b"%d (UID %d BODY[HEADER] {%d}" % (seq, u, len(hdr)), hdr))
                    out.append(b")")
                else:
                    out.append(head + b")")
            return "OK", out
        if cmd == "STORE":
            if self.readonly:
                raise imaplib.IMAP4.error(b"mailbox is read-only")
            self.box["msgs"][int(args[0])]["flags"].add(b"\\Seen")
            return "OK", [b""]
        raise imaplib.IMAP4.error(b"unknown command")

    def logout(self):
        return "BYE", [b""]

    def shutdown(self):
        pass


# ============================================================== 假 cloud-mail（本地 HTTP）
CM = {"users": {}, "tokens": {}, "logins": 0, "emails": [], "atts": {}, "http401": False, "no_all_route": False, "no_latest": False, "calls": []}


class CMHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _j(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _user(self):
        return CM["tokens"].get(self.headers.get("Authorization", ""))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/login":
            u = CM["users"].get(body.get("email"))
            if not u or u["pw"] != body.get("password"):
                return self._j({"code": 500, "message": "密码错误"})
            CM["logins"] += 1
            tok = "tok-%d-%s" % (CM["logins"], body["email"])
            CM["tokens"][tok] = body["email"]
            return self._j({"code": 200, "message": "success", "data": {"token": tok}})
        if self.path == "/api/email/send":   # 2026-12-03：照 cloud-mail，发件 accountId 要属于登录用户
            who = self._user()
            if not who:
                return self._j({"code": 401, "message": "身份认证失效，请重新登录"})
            own = CM["users"][who].get("addrs")
            mine = {i for i, _ in own} if own is not None else {1, 2}
            if int(body.get("accountId") or 0) not in mine:
                return self._j({"code": 500, "message": "发件账号不属于当前用户"})
            CM.setdefault("sent", []).append(body)
            return self._j({"code": 200, "data": [{"emailId": 900 + len(CM["sent"])}]})
        self._j({"code": 404}, 404)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        who = self._user()
        if not who:
            if CM["http401"]:
                return self._j({"code": 401, "message": "unauthorized"}, 401)
            return self._j({"code": 401, "message": "身份认证失效，请重新登录"})
        CM["calls"].append((u.path, dict(q)))
        if u.path == "/api/account/list":
            own = CM["users"][who].get("addrs")
            if own is not None:   # 2026-12-03：可配这个用户名下有哪些地址 [(accountId, email)]
                return self._j({"code": 200, "data": [{"accountId": i, "email": e, "isDel": 0, "allReceive": 0} for i, e in own]})
            return self._j({"code": 200, "data": [{"accountId": 1, "email": who, "name": "me", "isDel": 0},
                                                  {"accountId": 2, "email": "sales@" + who.split("@")[1], "isDel": 0}]})
        if u.path == "/api/my/loginUserInfo":
            adm = CM["users"][who].get("admin")
            return self._j({"code": 200, "data": {"type": 0 if adm else 2, "permKeys": ["*"] if adm else ["email:read"]}})
        if u.path == "/api/allEmail/list":
            # 照 cloud-mail：要管理员 / all-email:query，没权限 JSON code 403「权限不足」（HTTP 200）；老版本没有这个路由（HTTP 404）
            if CM["no_all_route"]:
                return self._j({"code": 404}, 404)
            if not CM["users"][who].get("admin"):
                return self._j({"code": 403, "message": "权限不足"})
            rows = sorted([e for e in CM["emails"] if e.get("type", 0) == 0], key=lambda e: -e["emailId"])
            if q.get("emailId"):
                rows = [e for e in rows if e["emailId"] < int(q["emailId"])]
            return self._j({"code": 200, "data": {"list": rows[:int(q.get("size") or 10)], "total": len(rows)}})
        if u.path in ("/api/email/latest", "/api/allEmail/latest"):
            # 2026-12-08 增量接口：emailId 比游标大的收件，新到旧，最多 50 封；老版本没有（HTTP 404）
            if CM.get("no_latest"):
                return self._j({"code": 404}, 404)
            last = int(q.get("emailId") or 0)
            if u.path == "/api/allEmail/latest":
                if not CM["users"][who].get("admin"):
                    return self._j({"code": 403, "message": "权限不足"})
                rows = [e for e in CM["emails"] if e.get("type", 0) == 0]
            else:
                own = CM["users"][who].get("addrs")
                mine = {i for i, _ in own} if own is not None else {1, 2}
                acc = int(q["accountId"])
                rows = [e for e in CM["emails"] if (e["accountId"] in mine if q.get("allReceive") == "1" else e["accountId"] == acc)]
            rows = sorted([e for e in rows if e["emailId"] > last], key=lambda e: -e["emailId"])
            return self._j({"code": 200, "data": rows[:50]})
        if u.path == "/api/email/list":
            acc = int(q["accountId"])
            own = CM["users"][who].get("addrs")
            mine = {i for i, _ in own} if own is not None else {1, 2}
            if q.get("allReceive") == "1":   # 登录用户名下所有地址
                rows = sorted([e for e in CM["emails"] if e["accountId"] in mine], key=lambda e: -e["emailId"])
            else:
                rows = sorted([e for e in CM["emails"] if e["accountId"] == acc], key=lambda e: -e["emailId"])
            if q.get("emailId"):
                rows = [e for e in rows if e["emailId"] < int(q["emailId"])]
            return self._j({"code": 200, "data": {"list": rows[:int(q.get("size") or 10)], "total": len(rows)}})
        if u.path.startswith("/oss/"):
            key = u.path[5:]
            data = CM["atts"].get(key)
            if data is None:
                return self._j({"code": 404}, 404)
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._j({"code": 404}, 404)


def cm_mail(eid, subject, acc=1, unread=0, att=None, ago=60, to="me@cm.example"):
    t = time.gmtime(time.time() - ago)
    e = {"emailId": eid, "accountId": acc, "sendEmail": "ceo@partner.cn", "name": "合作方", "subject": subject,
         "toEmail": to, "unread": unread, "isDel": 0, "type": 0,
         "content": "<div>cloud 正文 %d<img src=\"https://tracker.example/p.gif\"></div>" % eid, "text": "cloud 正文 %d" % eid,
         "createTime": time.strftime("%Y-%m-%d %H:%M:%S", t), "attList": []}
    if att:
        e["attList"] = [{"attId": 1, "filename": att[0], "mimeType": "application/pdf", "size": len(att[1]), "key": att[2]}]
        CM["atts"][att[2]] = att[1]
    CM["emails"].append(e)
    return e


# ============================================================== 公共夹具
class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = "mail-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.pack_patch = patch.object(ext, "_packs_state", return_value={"mail": True, "files": False, "notes": False,
                                                                         "mindmap": False})
        cls.pack_patch.start()
        ext._enabled_cache["map"] = None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_port
        cls.cm = ThreadingHTTPServer(("127.0.0.1", 0), CMHandler)
        threading.Thread(target=cls.cm.serve_forever, daemon=True).start()
        cls.cm_base = "http://127.0.0.1:%d" % cls.cm.server_port
        cls.imap_patch = patch.object(imaplib, "IMAP4_SSL", FakeIMAP)
        cls.imap_patch.start()
        cls.rt_patch = patch.object(mail_realtime, "ENABLED", False)   # 实时连接（2026-12-14）只在 test_mail_realtime 里开
        cls.rt_patch.start()
        cls.aid = chat_mod.CHAT_AGENTS[0][0]
        cls.aid2 = chat_mod.CHAT_AGENTS[1][0]
        cls._hist = {}
        for a in (cls.aid, cls.aid2):
            p = chat_mod.chat_history_path(a)
            try:
                with open(p, "rb") as fh:
                    cls._hist[p] = fh.read()
            except FileNotFoundError:
                cls._hist[p] = None

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.cm.shutdown()
        cls.cm.server_close()
        cls.imap_patch.stop()
        cls.rt_patch.stop()
        mail_realtime.stop_all()
        app._SESSIONS.pop(cls.token, None)
        for p, raw in cls._hist.items():
            if raw is None:
                try:
                    os.remove(p)
                except FileNotFoundError:
                    pass
            else:
                with open(p, "wb") as fh:
                    fh.write(raw)
        cls.pack_patch.stop()
        ext._enabled_cache["map"] = None

    def setUp(self):
        for a in store.accounts():
            store.drop_account(a["id"])
        store.save_settings({"agent_read": False, "cache_mb": 512})
        SERVERS.clear()
        CM.update(users={}, tokens={}, logins=0, emails=[], atts={}, http401=False, no_all_route=False, no_latest=False, calls=[])
        for k in list(cm_src._tokens):
            cm_src.forget_token(k)
        FakeIMAP.log[:] = []
        self.kick = patch.object(sync, "kick", return_value=[])   # 保存账号不在后台自动同步：测试里显式 run_now
        self.kick_mock = self.kick.start()
        self.emitted = []
        self.emit_patch = patch.object(events_mod, "emit", side_effect=lambda *a, **k: self.emitted.append((a, k)))
        self.emit_patch.start()

    def tearDown(self):
        self.kick.stop()
        self.emit_patch.stop()

    # ---- helpers ----
    def req(self, method, path, body=None, headers=None, auth=True, xwb=True):
        h = {"Connection": "close"}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        if xwb:
            h["X-WB"] = "1"
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        raw = r.read()
        hd = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        return r.status, hd, raw

    def js(self, *a, **k):
        st, hd, raw = self.req(*a, **k)
        try:
            return st, json.loads(raw.decode("utf-8"))
        except ValueError:
            return st, {"raw": raw}

    def add_gmail(self, user, pw="abcd efgh ijkl mnop", name=None, **kw):
        body = dict({"kind": "imap", "preset": "gmail", "user": user, "password": pw, "name": name or user.split("@")[0]}, **kw)
        st, r = self.js("POST", "/api/mail/account/save", body)
        self.assertEqual(st, 200, r)
        return r["account"]

    def gmail_box(self, user, pw="abcdefghijklmnop", uv=7):
        SERVERS.setdefault("imap.gmail.com", {})[user] = new_box(pw, uv)
        return SERVERS["imap.gmail.com"][user]

    def sync_ok(self, aid):
        ok, msg, n = sync.run_now(aid)
        self.assertTrue(ok, msg)
        return n

    def list_items(self, q=""):
        st, r = self.js("GET", "/api/mail/list?limit=100" + q)
        self.assertEqual(st, 200, r)
        return r


# ============================================================== MIME 与清洗
class MimeTest(unittest.TestCase):
    def test_gbk_rfc2047_and_8bit_headers(self):
        raw = make_mail("报价单：样品 A", ("张三", "wang@example.com"), "您好，附件是报价。", charset="gb2312")
        m = mime.parse_message(raw)
        self.assertEqual(m["subject"], "报价单：样品 A")
        self.assertEqual(m["from_name"], "张三")
        self.assertEqual(m["from_addr"], "wang@example.com")
        self.assertEqual(m["text"], "您好，附件是报价。")
        raw8 = "Subject: 测试八位 GBK 主题\r\nFrom: \"张三\" <a@b.c>\r\nContent-Type: text/plain; charset=gbk\r\n\r\n正文GBK".encode("gbk")
        m8 = mime.parse_message(raw8)
        self.assertEqual(m8["subject"], "测试八位 GBK 主题")
        self.assertEqual(m8["from_name"], "张三")
        self.assertEqual(m8["text"], "正文GBK")
        split = b"Subject: =?GB2312?B?suLK1A==?= =?GB2312?B?1vfM4g==?=\r\n\r\nx"
        self.assertEqual(mime.parse_message(split)["subject"], "测试主题")
        bad = b"Subject: =?x-nope?B?YWJj?=\r\nContent-Type: text/plain; charset=bogus\r\n\r\n\xe4\xbd\xa0\xe5\xa5\xbd"
        mb = mime.parse_message(bad)
        self.assertEqual(mb["text"], "你好", "不认识的 charset 按 UTF-8 兜底")

    def test_attachments_inline_and_fetch_by_idx(self):
        raw = make_mail("附件", body="见附件", html='<p>hi<img src="cid:logo1"></p>', att=("报价 12月.pdf", b"%PDF-1.4 x"),
                        inline_img=True)
        m = mime.parse_message(raw)
        names = [(a["name"], a["inline"]) for a in m["atts"]]
        self.assertIn(("报价 12月.pdf", False), names)
        self.assertTrue(any(a["inline"] for a in m["atts"]))
        self.assertIn("logo1", m["inline"])
        self.assertTrue(m["has_att"])
        att = [a for a in m["atts"] if not a["inline"]][0]
        self.assertEqual(mime.attachment_from_raw(raw, att["idx"]), ("报价 12月.pdf", "application/octet-stream", b"%PDF-1.4 x"))
        self.assertIsNone(mime.attachment_from_raw(raw, 99))

    def test_html_only_gives_text_and_snippet(self):
        raw = b"Subject: x\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<style>p{}</style><p>\xe7\xac\xac\xe4\xb8\x80\xe6\xae\xb5</p><p>B</p><script>bad()</script>"
        m = mime.parse_message(raw)
        self.assertEqual(m["text"], "第一段\n\nB")
        self.assertEqual(m["snippet"], "第一段 B")


class SanitizeTest(unittest.TestCase):
    def test_strips_scripts_handlers_and_bad_urls(self):
        src = ('<html><head><title>t</title><meta http-equiv="refresh" content="0;url=https://evil"></head><body onload="x()">'
               '<p onclick="steal()" style="color:red;background:url(https://t.example/bg.png)">您好</p>'
               '<script>alert(1)</script><iframe src="https://evil"></iframe><svg><script>x</script></svg>'
               '<a href="javascript:alert(1)">j</a><a href=" JaVa&#x09;script:alert(1)">k</a><a href="https://ok.example/a?b=1&c=2">ok</a>'
               '<img src="https://track.example/p.gif" width=1><img src="cid:logo1"><form action="https://evil"><input name=x><button>b</button></form>'
               '<div style="width:expression(alert(1))">e</div><base href="https://evil/"><object data="x"></object>'
               '<a href="mailto:a@b.c">m</a><style>@import url(https://evil/x.css); .a{background:url(https://t/x.png)}</style></body></html>')
        out, blocked = sanitize.sanitize_html(src, False, {"logo1": ("image/png", b"PNG")})
        low = out.lower()
        for bad in ("<script", "onclick", "onload", "javascript:", "<iframe", "<svg", "<form", "<input", "<button",
                    "expression(", "<base", "<object", "<meta", "@import", "track.example", "t.example", "<title"):
            self.assertNotIn(bad, low, bad)
        self.assertIn('href="https://ok.example/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer nofollow"', out)
        self.assertIn('href="mailto:a@b.c"', out)
        self.assertIn("data:image/png;base64,UE5H", out)
        self.assertEqual(blocked, 4, "远程 img + style 属性背景 + <style> 里 @import 和背景各一")
        out2, blocked2 = sanitize.sanitize_html(src, True, {})
        self.assertIn('src="https://track.example/p.gif"', out2)
        self.assertEqual(blocked2, 0)
        self.assertNotIn("javascript:", out2.lower())

    def test_text_mail_and_csp(self):
        h = sanitize.text_to_html("<b>x</b> 见 https://a.example/x?y=1")
        self.assertIn("&lt;b&gt;", h)
        self.assertIn('<a href="https://a.example/x?y=1" target="_blank"', h)
        self.assertIn("sandbox allow-popups", sanitize.csp(False))
        self.assertNotIn("https:", sanitize.csp(False).split("img-src")[1].split(";")[0])
        self.assertIn("https:", sanitize.csp(True))
        self.assertNotIn("allow-scripts", sanitize.csp(True))
        self.assertNotIn("allow-same-origin", sanitize.csp(True))


# ============================================================== 多账号、同步
class AccountsTest(Base):
    def test_two_gmail_plus_qq_unified_inbox_and_password_never_returned(self):
        b1 = self.gmail_box("boss@gmail.com")
        b2 = self.gmail_box("biz.factory@gmail.com", pw="zzzzyyyyxxxxwwww")
        SERVERS["imap.qq.com"] = {"12345@qq.com": new_box("qq-auth-code")}
        put_mail(b1, make_mail("工作邮件一", ("客户A", "a@x.com")))
        put_mail(b2, make_mail("工厂邮件一", ("供应商", "s@y.com")), seen=True)
        put_mail(SERVERS["imap.qq.com"]["12345@qq.com"], make_mail("QQ 邮件", ("朋友", "f@qq.com")))
        a1 = self.add_gmail("boss@gmail.com", name="Gmail 工作")
        a2 = self.add_gmail("biz.factory@gmail.com", pw="zzzz yyyy xxxx wwww", name="Gmail 工厂")
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "qq", "user": "12345@qq.com",
                                                          "password": "qq-auth-code", "name": "QQ"})
        self.assertEqual(st, 200, r)
        a3 = r["account"]
        self.assertEqual(len({a1["id"], a2["id"], a3["id"]}), 3)
        self.assertEqual(a1["host"], "imap.gmail.com")
        self.assertNotEqual(a1["color"], a2["color"], "新账号自动配不同颜色")
        # 同一个 Gmail 不能加两次；Outlook 个人号不支持
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "gmail", "user": "BOSS@gmail.com", "password": "x"})
        self.assertEqual(st, 400)
        self.assertIn("已经添加过", r["msg"])
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "outlook", "user": "a@outlook.com", "password": "x"})
        self.assertEqual(st, 400)
        self.assertIn("OAuth", r["msg"])
        for a in (a1, a2, a3):
            self.sync_ok(a["id"])
        r = self.list_items()
        subj = {x["subject"]: x for x in r["items"]}
        self.assertEqual(set(subj), {"工作邮件一", "工厂邮件一", "QQ 邮件"})
        self.assertEqual(subj["工作邮件一"]["account_name"], "Gmail 工作")
        self.assertTrue(subj["工作邮件一"]["unread"])
        self.assertFalse(subj["工厂邮件一"]["unread"])
        self.assertEqual(r["unread"], 2)
        # 按账号筛
        r2 = self.list_items("&account=" + a2["id"])
        self.assertEqual([x["subject"] for x in r2["items"]], ["工厂邮件一"])
        self.assertEqual([x["subject"] for x in self.list_items("&unread=1&account=" + a1["id"])["items"]], ["工作邮件一"])
        # 密码哪里都不回传
        secrets = ["abcd efgh ijkl mnop", "abcdefghijklmnop", "zzzz yyyy xxxx wwww", "qq-auth-code"]
        for path in ("/api/mail/accounts", "/api/mail/list", "/api/mail/status"):
            st, hd, raw = self.req("GET", path)
            self.assertEqual(st, 200)
            for s in secrets:
                self.assertNotIn(s.encode(), raw, path)
            self.assertNotIn(b'"password"', raw)
        st, r = self.js("GET", "/api/mail/accounts")
        self.assertTrue(all(a["has_secret"] for a in r["accounts"]))
        with open(os.path.join(store.root(), "accounts.json"), encoding="utf-8") as f:
            cfg = f.read()
        for s in secrets:
            self.assertNotIn(s, cfg)
        sp = os.path.join(store.root(), "secrets.json")
        self.assertEqual(stat.S_IMODE(os.stat(sp).st_mode), 0o600)
        self.assertEqual(store.get_secret(a2["id"]), "zzzz yyyy xxxx wwww")
        # Gmail 应用专用密码里的空格登录时去掉
        self.assertEqual(b2["logins"], 1)
        # 编辑：密码留空 = 不改
        st, r = self.js("POST", "/api/mail/account/save", {"id": a1["id"], "kind": "imap", "preset": "gmail",
                                                          "user": "boss@gmail.com", "name": "工作邮箱", "password": ""})
        self.assertEqual(st, 200, r)
        self.assertEqual(store.get_secret(a1["id"]), "abcd efgh ijkl mnop")
        self.assertEqual(r["account"]["name"], "工作邮箱")
        self.assertEqual(self.list_items("&account=" + a1["id"])["items"][0]["subject"], "工作邮件一", "只改名不清缓存")

    def test_incremental_events_and_server_state(self):
        box = self.gmail_box("boss@gmail.com")
        old = put_mail(box, make_mail("很久以前", date=time.time() - 90 * 86400), idate=time.time() - 90 * 86400)
        u1 = put_mail(box, make_mail("第一封"))
        a = self.add_gmail("boss@gmail.com")
        self.assertEqual(self.sync_ok(a["id"]), 1, "首次只回填最近 30 天")
        self.assertEqual(self.emitted, [], "首次回填不发事件")
        self.assertEqual(self.sync_ok(a["id"]), 0)
        # 新邮件：只拉新的，发事件
        before = len([x for x in FakeIMAP.log if x[0] == "login"])
        u2 = put_mail(box, make_mail("新报价", ("张三", "zhangsan@example.com"), "请查收", att=("a.xlsx", b"PK")))
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(len([x for x in FakeIMAP.log if x[0] == "login"]), before + 1)
        self.assertEqual(len(self.emitted), 1)
        args, kw = self.emitted[0]
        self.assertEqual(args[0:2], ("pack:mail", "mail.received"))
        p = args[2]
        self.assertEqual((p["subject"], p["from_addr"], p["from_name"], p["has_att"], p["account_address"]),
                         ("新报价", "zhangsan@example.com", "张三", True, "boss@gmail.com"))
        self.assertEqual(kw["dedupe_key"], p["id"])
        self.assertTrue(kw["event_id"].startswith("ev-"))
        self.assertTrue(p["url"].startswith("/?mode=mail&id=m"))
        ev = events_mod.get("mail.received")
        self.assertIsNotNone(ev)
        self.assertTrue(events_mod.public(ev)["sample"])
        # 服务器上读了 / 删了：同步过来
        box["msgs"][u1]["flags"].add(b"\\Seen")
        del box["msgs"][u2]
        self.sync_ok(a["id"])
        items = self.list_items()["items"]
        self.assertEqual([x["subject"] for x in items], ["第一封"])
        self.assertFalse(items[0]["unread"])
        self.assertNotIn(old, [int(k.split(":")[1]) for k in store.known_keys(a["id"])])

    def test_uidvalidity_change_resets_cache_without_events(self):
        box = self.gmail_box("boss@gmail.com", uv=7)
        put_mail(box, make_mail("旧库邮件"))
        a = self.add_gmail("boss@gmail.com")
        self.sync_ok(a["id"])
        self.assertEqual(store.get_state(a["id"])["uidvalidity"], 7)
        box["uv"] = 99
        box["msgs"].clear()
        put_mail(box, make_mail("重建后的邮件"))
        self.sync_ok(a["id"])
        self.assertEqual([x["subject"] for x in self.list_items()["items"]], ["重建后的邮件"])
        self.assertEqual(store.get_state(a["id"])["uidvalidity"], 99)
        self.assertEqual(self.emitted, [], "重建后的回填不当新邮件")

    def test_auth_failure_status_backoff_and_pause(self):
        self.gmail_box("boss@gmail.com", pw="right-password-x")
        a = self.add_gmail("boss@gmail.com", pw="wrong")
        ok, msg, _ = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertIn("应用专用密码", msg)
        st, r = self.js("GET", "/api/mail/accounts")
        s = r["accounts"][0]["status"]
        self.assertEqual(s["error_kind"], "auth")
        self.assertEqual(s["error_label"], "认证失败")
        self.assertGreaterEqual(s["next_at"] - int(time.time()), sync.AUTH_MIN_BACKOFF - 5)
        self.assertNotIn(b"wrong", self.req("GET", "/api/mail/accounts")[2])
        self.assertFalse(sync.due(store.account(a["id"])), "退避中不到点")
        sync.run_now(a["id"])
        sync.run_now(a["id"])
        self.assertEqual(sync.status_of(a["id"])["paused"], "auth", "连续 3 次认证失败暂停自动同步")
        # 改对密码：解除暂停、能同步
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "imap", "preset": "gmail",
                                                          "user": "boss@gmail.com", "password": "right-password-x"})
        self.assertEqual(st, 200)
        self.assertEqual(sync.status_of(a["id"])["paused"], "")
        self.assertTrue(sync.run_now(a["id"])[0])
        self.assertEqual(sync.status_of(a["id"])["last_error"], "")
        # 网络不通：别的账号不受影响
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "custom", "user": "x@nowhere.example",
                                                          "host": "imap.nowhere.example", "port": 993, "password": "p"})
        bad = r["account"]
        ok, msg, _ = sync.run_now(bad["id"])
        self.assertFalse(ok)
        self.assertEqual(sync.status_of(bad["id"])["error_kind"], "network")
        self.assertTrue(sync.run_now(a["id"])[0])

    def test_test_connection_and_validation(self):
        self.gmail_box("boss@gmail.com")
        st, r = self.js("POST", "/api/mail/account/test", {"kind": "imap", "preset": "gmail", "user": "boss@gmail.com",
                                                          "password": "abcd efgh ijkl mnop"})
        self.assertTrue(r["ok"], r)
        self.assertIn("连接成功", r["msg"])
        self.assertEqual(store.accounts(), [], "测试不保存")
        st, r = self.js("POST", "/api/mail/account/test", {"kind": "imap", "preset": "gmail", "user": "boss@gmail.com", "password": "nope"})
        self.assertFalse(r["ok"])
        self.assertEqual(r["kind"], "auth")
        for body, frag in (({"kind": "imap", "preset": "custom", "user": "a@b.c", "host": "bad host", "password": "x"}, "服务器地址"),
                           ({"kind": "imap", "preset": "custom", "user": "a@b.c", "host": "imap.b.c", "security": "none", "password": "x"}, "SSL"),
                           ({"kind": "imap", "preset": "gmail", "user": "", "password": "x"}, "邮箱地址"),
                           ({"kind": "cloudmail", "user": "a@b.c", "base": "http://mail.example.com", "password": "x"}, "https"),
                           ({"kind": "pop3", "user": "a@b.c", "password": "x"}, "类型")):
            st, r = self.js("POST", "/api/mail/account/save", body)
            self.assertEqual(st, 400, body)
            self.assertIn(frag, r["msg"])
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "gmail", "user": "new@gmail.com"})
        self.assertEqual(st, 400)
        self.assertIn("密码", r["msg"])

    def test_lazy_big_mail_attachment_and_delete(self):
        box = self.gmail_box("boss@gmail.com")
        put_mail(box, make_mail("大邮件", body="大正文" * 10, html="<p>大 <img src='https://t.example/x.png'></p>",
                                att=("合同.html", b"<script>alert(1)</script>")))
        a = self.add_gmail("boss@gmail.com")
        with patch.object(imap_src, "BODY_SYNC_MAX", 10):
            self.sync_ok(a["id"])
        it = self.list_items()["items"][0]
        self.assertEqual(store.get_msg(it["id"])["body_state"], "lazy")
        st, r = self.js("GET", "/api/mail/get?id=" + it["id"])
        self.assertEqual(st, 200, r)
        m = r["msg"]
        self.assertEqual(m["body_state"], "full")
        self.assertIn("大正文", m["text"])
        self.assertEqual(m["blocked"], 1)
        self.assertEqual([x["name"] for x in m["atts"]], ["合同.html"])
        # HTML 正文：清洗 + CSP sandbox，默认拦远程图
        st, hd, raw = self.req("GET", "/api/mail/body?id=" + it["id"], xwb=False)
        self.assertEqual(st, 200)
        self.assertIn("sandbox", hd["content-security-policy"])
        self.assertNotIn("allow-scripts", hd["content-security-policy"])
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertNotIn(b"t.example", raw)
        st, hd, raw = self.req("GET", "/api/mail/body?id=%s&img=1" % it["id"], xwb=False)
        self.assertIn(b"https://t.example/x.png", raw)
        self.assertIn("img-src data: https:", hd["content-security-policy"])
        st, hd, raw = self.req("GET", "/api/mail/body?id=" + it["id"], xwb=False, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)
        # 附件：危险类型一律 octet-stream + attachment
        st, hd, raw = self.req("GET", "/api/mail/att?id=%s&i=%d" % (it["id"], m["atts"][0]["i"]), xwb=False)
        self.assertEqual(st, 200)
        self.assertEqual(raw, b"<script>alert(1)</script>")
        self.assertEqual(hd["content-type"], "application/octet-stream")
        self.assertTrue(hd["content-disposition"].startswith("attachment;"))
        self.assertIn("UTF-8''%E5%90%88%E5%90%8C.html", hd["content-disposition"])
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertEqual(self.req("GET", "/api/mail/att?id=%s&i=99" % it["id"], xwb=False)[0], 404)
        # 已读 / 未读
        st, r = self.js("POST", "/api/mail/read", {"ids": [it["id"]], "read": True})
        self.assertEqual((st, r["unread"]), (200, 0))
        st, r = self.js("POST", "/api/mail/read", {"ids": [it["id"]], "read": False})
        self.assertEqual(r["unread"], 1)
        # 删除账号：缓存、游标、密钥一起清
        n_before = len(store.known_keys(a["id"]))
        self.assertEqual(n_before, 1)
        st, r = self.js("POST", "/api/mail/account/delete", {"id": a["id"]})
        self.assertEqual(st, 200)
        self.assertEqual(r["accounts"], [])
        self.assertEqual(store.known_keys(a["id"]), [])
        self.assertEqual(store.get_state(a["id"]), {})
        self.assertEqual(store.get_secret(a["id"]), "")
        self.assertIsNone(store.get_msg(it["id"]))
        self.assertEqual(store.q("SELECT COUNT(*) n FROM inline_img")[0]["n"], 0)
        self.assertEqual(self.js("POST", "/api/mail/account/delete", {"id": a["id"]})[0], 404)

    def test_prune_per_account_and_inline_images(self):
        box = self.gmail_box("boss@gmail.com")
        for i in range(15):
            put_mail(box, make_mail("第 %02d 封" % i, date=time.time() - (20 - i) * 60), idate=time.time() - (20 - i) * 60)
        put_mail(box, make_mail("带图", html='<p>logo<img src="cid:logo1"></p>', inline_img=True))
        a = self.add_gmail("boss@gmail.com", max=10)
        self.sync_ok(a["id"])
        self.assertEqual(len(store.known_keys(a["id"])), 10, "每个账号最多留 max 封")
        it = [x for x in self.list_items()["items"] if x["subject"] == "带图"][0]
        st, hd, raw = self.req("GET", "/api/mail/body?id=" + it["id"], xwb=False)
        self.assertIn(b'src="data:image/png;base64,', raw)


class CacheRecoveryTest(Base):
    def test_corrupt_cache_is_rebuilt(self):
        box = self.gmail_box("boss@gmail.com")
        put_mail(box, make_mail("坏缓存之后"))
        a = self.add_gmail("boss@gmail.com")
        self.sync_ok(a["id"])
        store.reset_db()
        path = os.path.join(store.root(), "cache.sqlite3")
        for suf in ("-wal", "-shm"):
            try:
                os.remove(path + suf)
            except FileNotFoundError:
                pass
        with open(path, "wb") as f:
            f.write(b"this is not a sqlite file" * 100)
        r = self.list_items()
        self.assertEqual(r["items"], [], "坏缓存改名重建，接口照常")
        self.assertTrue(any(n.startswith("cache.sqlite3.bad-") for n in os.listdir(store.root())))
        self.assertEqual(self.sync_ok(a["id"]), 1, "重新回填")
        self.assertEqual(self.emitted, [])


class SyncThreadTest(Base):
    def test_kick_runs_in_background_and_no_reentry(self):
        box = self.gmail_box("boss@gmail.com")
        put_mail(box, make_mail("后台同步"))
        a = self.add_gmail("boss@gmail.com")   # 先在 kick 被替身时加账号（不然保存时就起了真同步，和下面抢）
        self.kick.stop()
        try:
            gate = threading.Event()
            orig = imap_src.ImapSource.sync

            def slow(self_, state, ctx):
                gate.wait(5)
                return orig(self_, state, ctx)
            with patch.object(imap_src.ImapSource, "sync", slow):
                started = sync.kick(force=[a["id"]])
                self.assertEqual(started, [a["id"]])
                self.assertTrue(sync.running(a["id"]))
                self.assertEqual(sync.kick(force=[a["id"]]), [], "同一个账号不重入")
                self.assertFalse(sync.run_now(a["id"])[0])
                st, r = self.js("POST", "/api/mail/sync", {"id": a["id"]})
                self.assertEqual(st, 200)
                self.assertEqual(r["started"], [])
                gate.set()
                for _ in range(100):
                    if not sync.running(a["id"]):
                        break
                    time.sleep(0.05)
            self.assertFalse(sync.running(a["id"]))
            self.assertEqual([x["subject"] for x in self.list_items()["items"]], ["后台同步"])
        finally:
            self.kick_mock = self.kick.start()

    def test_cancelled_sync_writes_nothing(self):
        box = self.gmail_box("boss@gmail.com")
        put_mail(box, make_mail("删号途中"))
        a = self.add_gmail("boss@gmail.com")
        orig = imap_src.ImapSource.sync

        def and_delete(self_, state, ctx):
            res = orig(self_, state, ctx)
            store.drop_account(a["id"])   # 同步途中账号被删了
            return res
        with patch.object(imap_src.ImapSource, "sync", and_delete):
            ok, msg, n = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertEqual(store.q("SELECT COUNT(*) n FROM msgs")[0]["n"], 0)


# ============================================================== cloud-mail
class CloudMailTest(Base):
    def add_cm(self, pw="cm-pass-1", admin=False, **kw):
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1", "admin": admin}
        st, r = self.js("POST", "/api/mail/account/save", dict({"kind": "cloudmail", "base": self.cm_base + "/", "user": "me@cm.example",
                                                               "password": pw, "name": "自建邮箱"}, **kw))
        self.assertEqual(st, 200, r)
        return r["account"]

    def test_sync_incremental_and_relogin_on_401(self):
        cm_mail(1, "第一封 cloud", unread=1)
        cm_mail(2, "第二封 cloud", att=("报价.pdf", b"%PDF-cm", "attachments/abc.pdf"))
        cm_mail(3, "别的地址的信", acc=2)
        a = self.add_cm(cm_all=False)   # 关了「所有地址」= 原来的只收一个地址（2026-12-03 起新账号默认开，见 CloudMailAllTest）
        self.assertEqual(a["base"], self.cm_base)
        self.assertEqual(self.sync_ok(a["id"]), 2)
        self.assertEqual(CM["logins"], 1)
        items = {x["subject"]: x for x in self.list_items()["items"]}
        self.assertEqual(set(items), {"第一封 cloud", "第二封 cloud"})
        self.assertFalse(items["第一封 cloud"]["unread"])
        self.assertTrue(items["第二封 cloud"]["unread"])
        self.assertTrue(items["第二封 cloud"]["has_att"])
        # 令牌过期（JSON code 401）：自动重新登录一次
        CM["tokens"].clear()
        cm_mail(4, "过期后的新信")
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(CM["logins"], 2)
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.emitted[0][0][2]["subject"], "过期后的新信")
        # HTTP 401 也一样
        CM["tokens"].clear()
        CM["http401"] = True
        cm_mail(5, "HTTP401 后")
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(CM["logins"], 3)
        # 附件经 /oss/<key> 带令牌下载
        mid = items["第二封 cloud"]["id"]
        st, r = self.js("GET", "/api/mail/get?id=" + mid)
        st, hd, raw = self.req("GET", "/api/mail/att?id=%s&i=%d" % (mid, r["msg"]["atts"][0]["i"]), xwb=False)
        self.assertEqual((st, raw), (200, b"%PDF-cm"))
        self.assertEqual(hd["content-type"], "application/pdf")
        # 远程追踪图默认拦掉
        st, hd, raw = self.req("GET", "/api/mail/body?id=" + mid, xwb=False)
        self.assertNotIn(b"tracker.example", raw)
        self.assertIn("cloud 正文 2".encode(), raw)

    def test_test_connection_warns_admin_and_auth_failure(self):
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1", "admin": True}
        st, r = self.js("POST", "/api/mail/account/test", {"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                          "password": "cm-pass-1", "cm_all": False})
        self.assertTrue(r["ok"], r)
        self.assertIn("管理员", r["warn"])
        self.assertIn("me@cm.example", r["msg"])
        a = self.add_cm(pw="wrong", cm_all=False)
        ok, msg, _ = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertIn("密码错误", msg)
        self.assertEqual(sync.status_of(a["id"])["error_kind"], "auth")
        # 收件地址不存在
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "password": "cm-pass-1", "cm_address": "nobody@cm.example",
                                                          "cm_all": False})
        ok, msg, _ = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertIn("nobody@cm.example", msg)

    def test_base_url_rules(self):
        self.assertEqual(cm_src.norm_base("https://mail.example.com/api/"), "https://mail.example.com")
        self.assertEqual(cm_src.norm_base("http://127.0.0.1:8787"), "http://127.0.0.1:8787")
        for bad in ("http://mail.example.com", "ftp://x", "https://u:p@x.com", "https://x.com/?a=1", "javascript:alert(1)", ""):
            self.assertEqual(cm_src.norm_base(bad), "", bad)


# ============================================================== cloud-mail：显示该服务下所有地址的邮件（2026-12-03）
CM_SHOTS = os.environ.get("CM_SHOTS", "/workspace/work/cloudmail-shots")


class CloudMailAllTest(Base):
    def multi(self, admin=True, own=((1, "me@cm.example"),)):
        """一个 cloud-mail 服务、多个地址：登录用户名下的、别的用户名下的（accountId 5）、没人认领的（accountId 0）。"""
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1", "admin": admin, "addrs": list(own)}
        cm_mail(1, "发给我的", acc=1, to="me@cm.example")
        cm_mail(2, "发给销售的", acc=5, to="sales@cm.example", unread=1)
        cm_mail(3, "发给没人认领地址的", acc=0, to="nobody@cm.example")
        cm_mail(4, "大小写不同的地址", acc=0, to="Info@CM.example")

    def add(self, **kw):
        st, r = self.js("POST", "/api/mail/account/save", dict({"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                               "password": "cm-pass-1", "name": "公司邮箱"}, **kw))
        self.assertEqual(st, 200, r)
        return r["account"]

    def acct(self, aid):
        return next(a for a in self.list_items()["accounts"] if a["id"] == aid)

    def test_admin_sees_all_addresses_filter_and_reader(self):
        self.multi()
        a = self.add()
        self.assertTrue(a["cm_all"], "新账号默认开")
        self.assertTrue(store.account(a["id"])["cm_all"])
        self.assertEqual(self.sync_ok(a["id"]), 4)
        self.assertIn("/api/allEmail/list", [c[0] for c in CM["calls"]])
        self.assertEqual([c[1]["type"] for c in CM["calls"] if c[0] == "/api/allEmail/list"][0], "receive")
        r = self.list_items()
        items = {x["subject"]: x for x in r["items"]}
        self.assertEqual(len(items), 4)
        self.assertEqual(items["发给销售的"]["to_addr"], "sales@cm.example")
        self.assertEqual(items["大小写不同的地址"]["to_addr"], "info@cm.example")
        ac = self.acct(a["id"])
        self.assertEqual(ac["cm_scope"]["mode"], "all")
        self.assertEqual(ac["cm_scope"]["note"], "")
        self.assertEqual(ac["cm_scope"]["own"], ["me@cm.example"])
        self.assertEqual({x["addr"] for x in ac["cm_addrs"]}, {"me@cm.example", "sales@cm.example", "nobody@cm.example", "info@cm.example"})
        un = {x["addr"]: x["unread"] for x in ac["cm_addrs"]}
        self.assertEqual((un["sales@cm.example"], un["nobody@cm.example"]), (0, 1), "cloud-mail unread=1 是已读")
        # 按收件地址筛（不分大小写）
        self.assertEqual([x["subject"] for x in self.list_items("&to=sales%40cm.example")["items"]], ["发给销售的"])
        self.assertEqual([x["subject"] for x in self.list_items("&to=INFO%40cm.example&account=" + a["id"])["items"]], ["大小写不同的地址"])
        self.assertEqual(self.list_items("&to=sales%40cm.example&provider=gmail")["items"], [])
        self.assertEqual(self.js("GET", "/api/mail/list?to=%3Cscript%3E")[0], 400)
        # 读信：带收件地址
        st, g = self.js("GET", "/api/mail/get?id=" + items["发给没人认领地址的"]["id"])
        self.assertEqual(g["msg"]["to_addr"], "nobody@cm.example")
        # 增量：别的地址来了新信，照样算新邮件、发事件；没有反复登录（403 不当过期）
        cm_mail(6, "又一封给 nobody", acc=0, to="nobody@cm.example")
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(CM["logins"], 1)
        # 测试连接：说清楚能显示所有地址，并提醒是管理员
        st, t = self.js("POST", "/api/mail/account/test", {"id": a["id"]})
        self.assertTrue(t["ok"], t)
        self.assertIn("所有地址", t["msg"])
        self.assertIn("管理员", t["warn"])

    def test_not_admin_degrades_with_clear_chinese_note(self):
        self.multi(admin=False, own=((1, "me@cm.example"), (2, "sales2@cm.example")))
        cm_mail(7, "我名下第二个地址", acc=2, to="sales2@cm.example")
        a = self.add()
        self.assertEqual(self.sync_ok(a["id"]), 2, "降级成登录用户名下的地址（allReceive=1），别人的、没人认领的看不到")
        self.assertEqual(CM["logins"], 1, "权限不足（JSON 403）不当令牌过期去重新登录")
        self.assertEqual({x["subject"] for x in self.list_items()["items"]}, {"发给我的", "我名下第二个地址"})
        ac = self.acct(a["id"])
        self.assertEqual(ac["cm_scope"]["mode"], "user")
        self.assertIn("没有「全部邮件」权限", ac["cm_scope"]["note"])
        self.assertIn("管理员", ac["cm_scope"]["note"])
        self.assertEqual(ac["status"]["error"], "", "降级不算同步失败")
        st, t = self.js("POST", "/api/mail/account/test", {"id": a["id"]})
        self.assertTrue(t["ok"], t)
        self.assertIn("权限", t["warn"])
        # 老版本 cloud-mail 没有 allEmail 路由（HTTP 404）：同样降级，提示换成「版本」
        CM["no_all_route"] = True
        self.sync_ok(a["id"])
        self.assertIn("版本", self.acct(a["id"])["cm_scope"]["note"])
        # 管理员权限回来了：变宽，补拉，不清缓存
        CM["no_all_route"] = False
        CM["users"]["me@cm.example"]["admin"] = True
        self.assertEqual(self.sync_ok(a["id"]), 3, "补拉别人的 / 没人认领的 3 封，名下的 2 封不重拉")
        self.assertEqual(len(self.list_items()["items"]), 5)
        self.assertEqual(self.acct(a["id"])["cm_scope"]["note"], "")

    def test_old_account_auto_on_toggle_and_validation(self):
        self.multi()
        a = self.add(cm_all=False)
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual([c[1].get("allReceive") for c in CM["calls"] if c[0] == "/api/email/list"][-1], "0", "关了 = 只收一个地址")
        mine = self.list_items()["items"][0]
        self.js("POST", "/api/mail/read", {"ids": [mine["id"]], "read": True})
        # 模拟升级前的旧账号：账号没有 cm_all，同步状态没有 cm_mode
        old = dict(store.account(a["id"]))
        old.pop("cm_all")
        store.put_account(old)
        stt = store.get_state(a["id"])
        stt.pop("cm_mode")
        store.put_state(a["id"], stt)
        self.assertTrue(self.acct(a["id"])["cm_all"], "旧账号（没指定收取地址）自动生效")
        self.assertEqual(self.sync_ok(a["id"]), 3, "变宽：补拉别的地址，原来的不重拉")
        self.assertEqual(self.emitted, [], "补拉算回填，不发新邮件事件")
        items = {x["subject"]: x for x in self.list_items()["items"]}
        self.assertEqual(len(items), 4)
        self.assertEqual(items["发给我的"]["id"], mine["id"])
        self.assertFalse(items["发给我的"]["unread"], "变宽不清缓存，本地已读还在")
        # 保存时不带 cm_all（如启用 / 停用开关的旧页面）= 沿用
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "name": "改个名"})
        self.assertEqual(st, 200, r)
        self.assertNotIn("cm_all", store.account(a["id"]))
        # 关掉：变窄，清掉别的地址的缓存，马上重排同步
        self.kick_mock.reset_mock()
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "cm_all": False})
        self.assertEqual(st, 200, r)
        self.assertFalse(r["account"]["cm_all"])
        self.assertEqual(self.kick_mock.call_args[1].get("force"), [a["id"]])
        self.sync_ok(a["id"])
        self.assertEqual([x["subject"] for x in self.list_items()["items"]], ["发给我的"])
        self.assertEqual(self.acct(a["id"])["cm_addrs"], [])
        # 校验
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "cm_all": "yes"})
        self.assertEqual(st, 400, r)
        self.assertIn("开或关", r["msg"])
        # 旧账号显式填了收取地址：保持只收那一个
        o2 = dict(store.account(a["id"]), cm_address="me@cm.example")
        o2.pop("cm_all")
        store.put_account(o2)
        self.assertFalse(self.acct(a["id"])["cm_all"])

    def send_draft(self, did):
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": did})
        self.assertEqual(st, 200, r)
        c = r["confirm"]
        return c, self.js("POST", "/api/mail/draft/send", {"id": did, "confirm": c["token"]})

    def test_reply_forward_from_original_recipient(self):
        self.multi(own=((1, "me@cm.example"), (3, "sales@cm.example")))
        a = self.add()
        self.sync_ok(a["id"])
        items = {x["subject"]: x for x in self.list_items()["items"]}
        # 原收件地址在登录用户名下：回信就用它发
        st, r = self.js("GET", "/api/mail/draft/seed?reply_to=" + items["发给销售的"]["id"])
        sd = r["seed"]
        self.assertEqual((sd["send_from"], sd["from"], sd["from_note"]), ("sales@cm.example", "sales@cm.example", ""))
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": sd["to"], "subject": sd["subject"],
                                                        "text": "收到", "reply_to": items["发给销售的"]["id"]})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["draft"]["from"], "sales@cm.example")
        c, (st, r) = self.send_draft(r["draft"]["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(c["from"], "sales@cm.example")
        self.assertEqual(CM["sent"][-1]["accountId"], 3)
        self.assertIn("发件地址 sales@cm.example", r["msg"])
        # 不在名下（没人认领的地址）：转发改用账号地址，事先说明
        st, r = self.js("GET", "/api/mail/draft/seed?forward=" + items["发给没人认领地址的"]["id"])
        sd = r["seed"]
        self.assertEqual(sd["from"], "me@cm.example")
        self.assertIn("nobody@cm.example", sd["from_note"])
        self.assertIn("不在登录用户名下", sd["from_note"])
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "x@y.cn", "subject": sd["subject"],
                                                        "text": "转给你", "forward_of": items["发给没人认领地址的"]["id"]})
        c, (st, r) = self.send_draft(r["draft"]["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(c["from"], "me@cm.example")
        self.assertIn("nobody@cm.example", c["from_note"])
        self.assertEqual(CM["sent"][-1]["accountId"], 1)
        self.assertIn("不在登录用户名下", r["msg"])
        # 名下变了（同步记的 cm_own 过期）：发送时按实时名下地址再核对一次
        CM["users"]["me@cm.example"]["addrs"] = [(1, "me@cm.example")]
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": sd["to"] or "x@y.cn", "subject": "Re",
                                                        "text": "再回", "reply_to": items["发给销售的"]["id"]})
        c, (st, r) = self.send_draft(r["draft"]["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(CM["sent"][-1]["accountId"], 1)
        # IMAP 账号的草稿不受影响
        self.assertEqual(mail_pack.draftweb.from_info({"send_from": "x@y.cn"}, {"kind": "imap", "user": "u@gmail.com"}),
                         ("u@gmail.com", ""))


@unittest.skipIf(sync_playwright is None, "没有 playwright")
class CloudMailBrowserTest(Base):
    def test_address_chips_desktop_and_mobile(self):
        os.makedirs(CM_SHOTS, exist_ok=True)
        for user, name, n in (("boss@gmail.com", "boss", 2), ("shop.sales@gmail.com", "shop.sales", 1)):
            box = self.gmail_box(user)
            for k in range(n):
                put_mail(box, make_mail("%s 的第 %d 封" % (name, k + 1), ("客户%d" % k, "c%d@x.cn" % k), "正文"),
                         idate=time.time() - (40 + k) * 60)
            self.sync_ok(self.add_gmail(user, name=name)["id"])
        CM["users"]["admin@example.com"] = {"pw": "cm-pass-1", "admin": True, "addrs": [(1, "admin@example.com")]}
        addrs = [("admin@example.com", 1, 2), ("asd@example.com", 0, 4), ("carol@example.com", 0, 2),
                 ("info@example.com", 0, 1), ("zoe@example.com", 2, 2)]
        eid = 0
        for addr, acc, n in addrs:
            for k in range(n):
                eid += 1
                cm_mail(eid, "%s 的询价 %d" % (addr.split("@")[0], k + 1), acc=acc, to=addr, unread=0 if k == 0 else 1, ago=60 * eid)
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "cloudmail", "base": self.cm_base, "user": "admin@example.com",
                                                          "password": "cm-pass-1", "name": "公司邮箱"})
        cid = r["account"]["id"]
        self.sync_ok(cid)
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        with sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                ctx = br.new_context(viewport=vp, device_scale_factor=1 if name == "desktop" else 2)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto("http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1" % self.port)
                pg.wait_for_selector("#wbmPChips .chip[data-prov=cloudmail]", timeout=10000)
                # 全部：列表行标出 cloud-mail 信的收件地址
                pg.wait_for_selector(".wbm-row .wbm-to", timeout=5000)
                self.assertEqual(pg.locator("#wbmTChips .chip").count(), 0, "没选 cloud-mail 时不出地址 chip")
                pg.screenshot(path=os.path.join(CM_SHOTS, "cm-%s-all.png" % name))
                # 选 cloud-mail 分组：只有一个账号，第二级显示收件地址
                pg.locator("#wbmPChips .chip[data-prov=cloudmail]").click()
                pg.wait_for_function("() => document.querySelectorAll('#wbmChips .chip[data-to]').length === 6")
                labels = pg.evaluate("() => Array.from(document.querySelectorAll('#wbmChips .chip .wbm-cn')).map(e => e.textContent)")
                self.assertEqual(labels[0], "全部地址")
                self.assertEqual(sorted(labels[1:]), ["admin", "asd", "carol", "info", "zoe"], "同一个域名只显示 @ 前面")
                self.assertEqual(pg.locator(".wbm-row").count(), 11)
                bad = pg.evaluate("() => { const de = document.documentElement; return de.scrollWidth > de.clientWidth + 1; }")
                self.assertFalse(bad, "页面不横向溢出")
                pg.screenshot(path=os.path.join(CM_SHOTS, "cm-%s-addresses.png" % name))
                # 选一个地址
                pg.locator("#wbmChips .chip[data-to='asd@example.com']").click()
                pg.wait_for_function("() => document.querySelectorAll('.wbm-row').length === 4")
                self.assertEqual(pg.locator(".wbm-row .wbm-to").count(), 0, "按地址筛了就不在行里重复标")
                self.assertTrue(pg.locator("#wbmChips .chip.on[data-to='asd@example.com']").count() == 1)
                pg.screenshot(path=os.path.join(CM_SHOTS, "cm-%s-one-address.png" % name))
                # 记住筛选：刷新后还在
                pg.reload()
                pg.wait_for_selector("#wbmChips .chip.on[data-to='asd@example.com']", timeout=10000)
                # 读信：收件地址
                pg.locator(".wbm-row").first.click()
                pg.wait_for_selector("#wbmRdMask.open #wbmRdMeta .wbm-to-b", timeout=10000)
                self.assertEqual(pg.locator("#wbmRdMeta .wbm-to-b").text_content(), "asd@example.com")
                pg.wait_for_timeout(500)
                pg.screenshot(path=os.path.join(CM_SHOTS, "cm-%s-read.png" % name))
                # 转发：发件地址不在名下，事先说明
                pg.locator("#wbmRdFwd").click()
                pg.wait_for_selector("#wbmDfMask.open", timeout=10000)
                pg.wait_for_function("() => document.getElementById('wbmDfVia').textContent.indexOf('不在登录用户名下') >= 0")
                pg.wait_for_timeout(400)
                pg.screenshot(path=os.path.join(CM_SHOTS, "cm-%s-forward.png" % name))
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(300)
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(500)
                # 账号页：卡片写明范围；编辑表单有开关
                pg.locator("#wbmTabs a[data-tab=accounts]").click()
                card = pg.locator(".wbm-card[data-id='%s']" % cid)
                card.wait_for(timeout=5000)
                self.assertIn("显示服务下所有地址的邮件", card.text_content())
                card.locator("button[data-act=edit]").click()
                pg.wait_for_selector("#wbmAcMask.open #wbmFAll", timeout=5000)
                self.assertTrue(pg.locator("#wbmFAll").is_checked())
                self.assertEqual(pg.locator("#wbmFAddrL").text_content(), "默认发件地址（可空）")
                pg.locator("#wbmFAll").scroll_into_view_if_needed()
                pg.wait_for_timeout(400)
                pg.screenshot(path=os.path.join(CM_SHOTS, "cm-%s-settings.png" % name))
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(400)
                self.assertEqual(errs, [], errs)
                ctx.close()
            # 非管理员：降级提示条
            CM["users"]["admin@example.com"]["admin"] = False
            self.sync_ok(cid)
            ctx = br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
            ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
            pg = ctx.new_page()
            pg.goto("http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1" % self.port)
            pg.wait_for_selector("#wbmAlerts .wbm-alert.info", timeout=10000)
            self.assertIn("没有「全部邮件」权限", pg.locator("#wbmAlerts").text_content())
            pg.screenshot(path=os.path.join(CM_SHOTS, "cm-mobile-not-admin.png"))
            ctx.close()
            br.close()


# ============================================================== 路由鉴权
class RouteAuthTest(Base):
    def test_login_xwb_same_origin(self):
        for path in ("/api/mail/list", "/api/mail/accounts", "/api/mail/status", "/api/mail/get?id=m" + "0" * 23,
                     "/api/mail/body?id=m" + "0" * 23, "/api/mail/att?id=m" + "0" * 23 + "&i=0"):
            st, _, _ = self.req("GET", path, auth=False)
            self.assertEqual(st, 401, path)
        for path in ("/api/mail/list", "/api/mail/accounts", "/api/mail/status", "/api/mail/get?id=x"):
            st, _, _ = self.req("GET", path, xwb=False)
            self.assertEqual(st, 403, path)
        for path in ("/api/mail/account/save", "/api/mail/account/delete", "/api/mail/account/test", "/api/mail/sync",
                     "/api/mail/read", "/api/mail/settings"):
            self.assertEqual(self.req("POST", path, {}, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, {}, xwb=False)[0], 403, path)
            st, _, _ = self.req("POST", path, {}, headers={"Origin": "https://evil.example"})
            self.assertEqual(st, 403, path)
            st, _, _ = self.req("POST", path, {}, headers={"Sec-Fetch-Site": "cross-site"})
            self.assertEqual(st, 403, path)
        st, _, _ = self.req("POST", "/api/mail/read", b"x" * (70 * 1024), headers={"Content-Type": "application/json"})
        self.assertEqual(st, 413)
        self.assertEqual(self.js("GET", "/api/mail/get?id=../../etc")[0], 404)
        self.assertEqual(self.js("GET", "/api/mail/list?before=bad")[0], 400)

    def test_page_and_static_versions(self):
        st, hd, raw = self.req("GET", "/?mode=mail&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)
        html = raw.decode("utf-8")
        self.assertEqual(views.ASSET_VER, "20261214rt1")
        self.assertIn('id="wbmPChips"', html)
        self.assertIn("/static/mail.js?v=" + views.ASSET_VER, html)
        self.assertIn("/static/mail.css?v=" + views.ASSET_VER, html)
        self.assertEqual(html.count("<audio"), 0)
        self.assertIn('href="/?mode=mail"', html, "侧栏一级入口")
        st, hd, raw = self.req("GET", "/static/mail.js?v=" + views.ASSET_VER, xwb=False)
        self.assertEqual(st, 200)
        js = raw.decode("utf-8")
        for es6 in ("=>", "`", "let ", "const ", "class "):
            self.assertNotIn(es6, js, "mail.js 要是 ES5：" + es6)
        self.assertIn("WBC.", js)
        self.assertEqual(self.req("GET", "/static/mail.css?v=" + views.ASSET_VER, xwb=False)[0], 200)
        st, hd, raw = self.req("GET", "/?mode=mail&view=accounts&id=m" + "a" * 23 + "&_wb_player_frame=1", xwb=False)
        self.assertIn('data-tab="accounts"', raw.decode())
        self.assertIn('data-focus="m' + "a" * 23 + '"', raw.decode())
        st, hd, raw = self.req("GET", "/?mode=mail&id=%22onx%3D&_wb_player_frame=1", xwb=False)
        self.assertIn('data-focus=""', raw.decode())


# ============================================================== 能力、交给 Agent、首页卡片、搜索、备份
class InteropTest(Base):
    def seed(self):
        box = self.gmail_box("boss@gmail.com")
        put_mail(box, make_mail("报价确认", ("张三", "zhangsan@example.com"), "李四您好，报价 7820"))
        put_mail(box, make_mail("周报", ("同事", "c@x.cn"), "本周进展"), seen=True)
        a = self.add_gmail("boss@gmail.com", name="Gmail 工作")
        self.sync_ok(a["id"])
        return a

    def test_agent_privacy_gate_handoff_and_audit(self):
        self.seed()
        code, out = caps.call("agent:" + self.aid, "mail.accounts", {})
        self.assertEqual(code, 200)
        self.assertEqual(out["accounts"][0]["name"], "Gmail 工作")
        self.assertFalse(out["agent_read"])
        code, out = caps.call("agent:" + self.aid, "mail.list", {})
        self.assertEqual(code, 403)
        self.assertIn("允许", out["msg"])
        self.assertEqual(caps.call("plugin:visit_log", "mail.search", {"q": "报价"})[0], 403)
        code, out = caps.call("pack:files", "mail.search", {"q": "报价"})
        self.assertEqual(code, 200, out)
        mid = out["items"][0]["id"]
        self.assertEqual(caps.call("agent:" + self.aid, "mail.get", {"id": mid})[0], 403)
        # 交给 Agent：这一封能读，别的 Agent 和别的邮件不行
        res = handoff_mod.handoff("mail", self.aid, "请总结要点", [{"type": "mail", "id": mid, "name": "x"}])
        self.assertTrue(res["ok"])
        hist = chat_mod.chat_load(self.aid)
        last = hist[-1]["text"]
        self.assertIn("报价确认", last)
        self.assertIn("李四您好", last)
        self.assertIn("mail.get", last)
        code, out = caps.call("agent:" + self.aid, "mail.get", {"id": mid})
        self.assertEqual(code, 200, out)
        self.assertIn("7820", out["mail"]["text"])
        self.assertEqual(out["mail"]["from"], "张三 <zhangsan@example.com>")
        self.assertEqual(caps.call("agent:" + self.aid2, "mail.get", {"id": mid})[0], 403)
        other = [x["id"] for x in self.list_items()["items"] if x["id"] != mid][0]
        self.assertEqual(caps.call("agent:" + self.aid, "mail.get", {"id": other})[0], 403)
        with self.assertRaises(ValueError):
            handoff_mod.handoff("mail", self.aid, "x", [{"type": "file", "id": mid}])
        # 用户允许后都能读；审计记了谁读了哪封
        st, r = self.js("POST", "/api/mail/settings", {"agent_read": True})
        self.assertTrue(r["settings"]["agent_read"])
        code, out = caps.call("agent:" + self.aid2, "mail.list", {"unread": True})
        self.assertEqual(code, 200)
        self.assertEqual([x["subject"] for x in out["items"]], ["报价确认"])
        self.assertEqual(caps.call("agent:" + self.aid2, "mail.search", {"q": "周报", "account": "Gmail 工作"})[1]["items"][0]["subject"], "周报")
        self.assertEqual(caps.call("agent:" + self.aid2, "mail.list", {"account": "nope"})[0], 400)
        with open(os.path.join(store.root(), "access.log"), encoding="utf-8") as f:
            log = f.read()
        self.assertIn(self.aid + " mail.get " + mid, log)
        self.assertNotIn("7820", log, "审计不记内容")
        tools = {c["name"]: c for c in caps.api_list()["capabilities"]}
        for n in ("mail.accounts", "mail.list", "mail.search", "mail.get", "data.mail"):
            self.assertEqual(tools[n]["mode"], "read")
        self.assertFalse(tools["search.source.mail"]["agent"])
        self.assertNotIn("mail.send", tools, "第一版不发信")

    def test_data_mail_home_card_search_backup(self):
        self.seed()
        code, out = caps.call("agent:" + self.aid, "data.mail", {})
        self.assertEqual(code, 200)
        self.assertEqual(out["data"]["unread"], 1)
        self.assertNotIn("报价确认", json.dumps(out, ensure_ascii=False), "data.mail 不含内容")
        card = mail_pack.home_card()
        self.assertEqual(card["type"], "list")
        self.assertEqual(len(card["items"]), 1)
        it = card["items"][0]
        self.assertEqual(it["title"], "报价确认")
        self.assertTrue(it["sub"].startswith("张三 · "))
        self.assertEqual(it["badge"], "Gmail 工作")
        self.assertTrue(it["url"].startswith("/?mode=mail&id=m"))
        self.assertLessEqual(len(card["actions"]), 2)
        st, r = self.js("GET", "/api/home/cards?ids=pack:mail:unread")
        self.assertEqual(st, 200, r)
        self.assertIn("报价确认", json.dumps(r, ensure_ascii=False))
        out = search_mod.search("报价 张三")
        g = {x["type"]: x for x in out["groups"]}
        self.assertIn("mail", g)
        self.assertEqual(g["mail"]["label"], "邮件")
        self.assertEqual(g["mail"]["items"][0]["title"], "报价确认")
        self.assertTrue(g["mail"]["items"][0]["url"].startswith("/?mode=mail&id=m"))
        from wbcore import backup
        decl = dict(backup._pack_decls())
        self.assertEqual(decl.get("data/mail/accounts.json"), "plugins")
        self.assertEqual(decl.get("data/mail/secrets.json"), "secrets")
        self.assertNotIn("data/mail/cache.sqlite3", decl)
        # 没有账号时的空卡片
        for a in store.accounts():
            store.drop_account(a["id"])
        card = mail_pack.home_card()
        self.assertEqual(card["items"], [])
        self.assertIn("添加", card["empty"])

    def test_pack_disabled_hides_everything(self):
        self.seed()
        with patch.object(ext, "_packs_state", return_value={"mail": False}):
            ext._enabled_cache["map"] = None
            try:
                self.assertEqual(self.req("GET", "/api/mail/list")[0], 404)
                self.assertEqual(caps.call("agent:" + self.aid, "mail.list", {})[0], 409)
                self.assertNotIn("mail", {x["type"] for x in search_mod.search("报价")["groups"]})
            finally:
                ext._enabled_cache["map"] = None


# ============================================================== 按邮箱类型分组（服务商识别，2026-12-02）
class ProviderTest(unittest.TestCase):
    def test_detect_rules(self):
        from packs.mail import provider as P
        cases = [
            ({"kind": "imap", "auth": "oauth", "host": "imap.gmail.com"}, "gmail"),
            ({"kind": "imap", "preset": "custom", "host": "imap.gmail.com"}, "gmail"),
            ({"kind": "imap", "preset": "qq", "host": "imap.qq.com"}, "qq"),
            ({"kind": "imap", "preset": "exmail", "host": "imap.exmail.qq.com"}, "qq_ex"),
            ({"kind": "imap", "preset": "custom", "host": "hwimap.exmail.qq.com"}, "qq_ex"),
            ({"kind": "imap", "preset": "163", "host": "imap.163.com"}, "netease"),
            ({"kind": "imap", "preset": "126", "host": "imap.126.com"}, "netease"),
            ({"kind": "imap", "preset": "custom", "host": "outlook.office365.com"}, "outlook"),
            ({"kind": "imap", "preset": "custom", "host": "imap-mail.outlook.com"}, "outlook"),
            ({"kind": "cloudmail", "preset": "cloudmail", "base": "https://mail.example.com"}, "cloudmail"),
            ({"kind": "imap", "preset": "custom", "host": "cloud-mail.example.com"}, "cloudmail"),
            ({"kind": "imap", "preset": "custom", "host": "imap.example.com"}, "other"),
            # 只认真正的子域，不认「假装是」的主机
            ({"kind": "imap", "preset": "custom", "host": "imap.gmail.com.evil.cn"}, "other"),
            ({"kind": "imap", "preset": "custom", "host": "notqq.com"}, "other"),
            ({"kind": "imap", "preset": "custom", "host": "IMAP.QQ.COM."}, "qq"),
            ({}, "other"), (None, "other"),
        ]
        for a, want in cases:
            self.assertEqual(P.detect(a), want, a)
        # 手动分组优先；不认识的分组当没设
        self.assertEqual(P.of({"host": "imap.example.com", "provider_set": "qq"}), "qq")
        self.assertEqual(P.of({"host": "imap.qq.com", "provider_set": "bogus"}), "qq")
        self.assertEqual(P.clean_set(""), "")
        self.assertEqual(P.clean_set("auto"), "")
        self.assertEqual(P.clean_set(None), "")
        self.assertEqual(P.clean_set("netease"), "netease")
        for bad in ("bogus", 3, ["qq"], "GMAIL"):
            with self.assertRaises(ValueError):
                P.clean_set(bad)
        # 名字去掉同服务商的域名后缀，别的不动
        self.assertEqual(P.short_name("demo2021@gmail.com", "gmail"), "demo2021")
        self.assertEqual(P.short_name("Demo@GMAIL.com", "gmail"), "Demo")
        self.assertEqual(P.short_name("12345@qq.com", "qq"), "12345")
        self.assertEqual(P.short_name("a@163.com", "netease"), "a")
        self.assertEqual(P.short_name("a@qq.com", "gmail"), "a@qq.com")
        self.assertEqual(P.short_name("QQ邮箱", "qq"), "QQ邮箱")
        self.assertEqual(P.short_name("@gmail.com", "gmail"), "@gmail.com")
        # 表：每种一个字的徽标、6 位色、中文显示名，id 唯一，顺序固定（Gmail 在前、其他在最后）
        cat = P.catalog()
        self.assertEqual([c["id"] for c in cat], ["gmail", "qq", "qq_ex", "netease", "outlook", "cloudmail", "other"])
        self.assertEqual([c["mark"] for c in cat], ["G", "Q", "企", "网", "O", "云", "@"])
        for c in cat:
            self.assertRegex(c["color"], r"^#[0-9a-f]{6}$")
            self.assertTrue(c["label"] and c["short"])

            def lum(h):
                v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
                v = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
                return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
            self.assertGreaterEqual(1.05 / (lum(c["color"]) + 0.05), 4.5, "白字徽标对比度 %s" % c["id"])

    def test_home_card_mark_render(self):
        from wbcore import views_home as VH
        h = VH.card_body({"type": "list", "items": [
            {"title": "主题", "badge": "工作", "url": "/?mode=mail", "mark": {"text": "G", "color": "#d93025", "title": "Gmail"}},
            {"title": "坏颜色", "mark": {"text": "<b>", "color": "red;background:url(x)", "title": '"><script>'}},
            {"title": "没字", "mark": {"text": " ", "color": "#000000"}},
            {"title": "不是对象", "mark": "G"}]})
        self.assertIn('<span class="hc-mk" style="background:#d93025" title="Gmail" aria-label="Gmail">G</span><span class="hc-b">工作</span>', h)
        self.assertIn('style="background:#64748b"', h, "颜色不合格用灰色")
        self.assertNotIn("url(x)", h)
        self.assertNotIn("<script>", h)
        self.assertNotIn("<b>", h)
        self.assertEqual(h.count("hc-mk"), 2)


class ProviderApiTest(Base):
    def save(self, body, code=200):
        st, r = self.js("POST", "/api/mail/account/save", body)
        self.assertEqual(st, code, r)
        return r

    def test_provider_fields_filter_override_and_compat(self):
        g1 = self.gmail_box("demo2021@gmail.com")
        g2 = self.gmail_box("carol@gmail.com")
        SERVERS["imap.qq.com"] = {"12345@qq.com": new_box("qq-code")}
        put_mail(g1, make_mail("G1 邮件", ("客户A", "a@x.com")))
        put_mail(g2, make_mail("G2 邮件", ("客户B", "b@x.com")))
        put_mail(SERVERS["imap.qq.com"]["12345@qq.com"], make_mail("QQ 邮件", ("朋友", "f@qq.com")))
        a1 = self.add_gmail("demo2021@gmail.com", name="demo2021@gmail.com")
        a2 = self.add_gmail("carol@gmail.com")
        a3 = self.save({"kind": "imap", "preset": "qq", "user": "12345@qq.com", "password": "qq-code", "name": "QQ邮箱"})["account"]
        a4 = self.save({"kind": "imap", "preset": "exmail", "user": "zhang", "password": "x", "name": "企业邮"})["account"]
        a5 = self.save({"kind": "imap", "preset": "163", "user": "li@163.com", "password": "x"})["account"]
        a6 = self.save({"kind": "imap", "preset": "custom", "user": "me@example.com", "password": "x", "host": "outlook.office365.com",
                        "port": 993, "security": "ssl"})["account"]
        a7 = self.save({"kind": "imap", "preset": "custom", "user": "me@example.com", "password": "x", "host": "imap.example.com",
                        "port": 993, "security": "ssl"})["account"]
        for a in (a1, a2, a3):
            self.sync_ok(a["id"])
        st, r = self.js("GET", "/api/mail/accounts")
        self.assertEqual(st, 200)
        self.assertEqual([p["id"] for p in r["providers"]][:2], ["gmail", "qq"])
        got = {a["id"]: a for a in r["accounts"]}
        want = {a1["id"]: "gmail", a2["id"]: "gmail", a3["id"]: "qq", a4["id"]: "qq_ex", a5["id"]: "netease",
                a6["id"]: "outlook", a7["id"]: "other"}
        for aid, pv in want.items():
            self.assertEqual(got[aid]["provider"], pv)
            self.assertEqual(got[aid]["provider_auto"], pv)
            self.assertEqual(got[aid]["provider_set"], "")
        self.assertEqual(got[a1["id"]]["name_short"], "demo2021", "去掉 @gmail.com")
        self.assertEqual(got[a1["id"]]["name"], "demo2021@gmail.com", "显示名本身不改")
        self.assertEqual(got[a3["id"]]["name_short"], "QQ邮箱")
        self.assertEqual((got[a3["id"]]["provider_label"], got[a3["id"]]["provider_mark"]), ("QQ 邮箱", "Q"))
        self.assertEqual(got[a4["id"]]["provider_mark"], "企")
        # 列表：行带 provider；provider= 只看这一种；和 account 一起给时取交集
        r = self.list_items()
        self.assertEqual(r["providers"][0]["id"], "gmail")
        self.assertEqual({x["subject"]: x["provider"] for x in r["items"]}, {"G1 邮件": "gmail", "G2 邮件": "gmail", "QQ 邮件": "qq"})
        self.assertEqual(sorted(x["subject"] for x in self.list_items("&provider=gmail")["items"]), ["G1 邮件", "G2 邮件"])
        self.assertEqual([x["subject"] for x in self.list_items("&provider=qq")["items"]], ["QQ 邮件"])
        self.assertEqual(self.list_items("&provider=netease")["items"], [])
        self.assertEqual(self.list_items("&provider=qq&account=" + a1["id"])["items"], [])
        self.assertEqual([x["subject"] for x in self.list_items("&provider=gmail&account=" + a1["id"])["items"]], ["G1 邮件"])
        self.assertEqual([x["subject"] for x in self.list_items("&provider=gmail&unread=1&q=G2")["items"]], ["G2 邮件"])
        self.assertEqual(self.list_items("&provider=gmail")["unread"], 3, "unread 仍是全部账号的")
        for bad in ("bogus", "GMAIL", "%3Cx%3E"):
            st, r = self.js("GET", "/api/mail/list?provider=" + bad)
            self.assertEqual(st, 400, bad)
        mid = [x for x in self.list_items()["items"] if x["subject"] == "QQ 邮件"][0]["id"]
        st, r = self.js("GET", "/api/mail/get?id=" + mid)
        self.assertEqual(r["msg"]["provider"], "qq")
        # 能力 mail.accounts 也带服务商
        code, out = caps.call("agent:" + self.aid, "mail.accounts", {})
        self.assertEqual({a["id"]: a["provider"] for a in out["accounts"]}[a4["id"]], "qq_ex")
        # 手动分组：其他 → QQ；只改别的字段（没给 provider_set）不丢；给 "" 回到自动；不认识 400 且不写
        body = {"id": a7["id"], "kind": "imap", "preset": "custom", "user": "me@example.com", "host": "imap.example.com",
                "port": 993, "security": "ssl", "provider_set": "qq"}
        a = self.save(body)["account"]
        self.assertEqual((a["provider"], a["provider_auto"], a["provider_set"]), ("qq", "other", "qq"))
        self.assertIn(a7["id"], [x["id"] for x in self.list_items()["accounts"] if x["provider"] == "qq"])
        b2 = dict(body)
        b2.pop("provider_set")
        b2["name"] = "改个名"
        b2["enabled"] = False
        a = self.save(b2)["account"]
        self.assertEqual((a["provider"], a["name"]), ("qq", "改个名"), "没给分组字段 = 不改")
        r = self.save(dict(body, provider_set="bogus"), 400)
        self.assertIn("分组", r["msg"])
        self.assertEqual(store.account(a7["id"])["provider_set"], "qq")
        a = self.save(dict(body, provider_set=""))["account"]
        self.assertEqual((a["provider"], a["provider_set"]), ("other", ""))
        # Google 登录的账号也能手动改分组
        a = self.save({"id": a2["id"], "kind": "imap", "preset": "gmail", "user": "carol@gmail.com", "provider_set": "netease"})["account"]
        self.assertEqual(a["provider"], "netease")
        # 旧数据：accounts.json 里没有 provider_set / 是乱值 → 自动识别
        d = store.load_all()
        for x in d["accounts"]:
            if x["id"] == a2["id"]:
                x.pop("provider_set", None)
            if x["id"] == a3["id"]:
                x["provider_set"] = "<script>"
        store._save_all(d)
        got = {a["id"]: a for a in self.js("GET", "/api/mail/accounts")[1]["accounts"]}
        self.assertEqual((got[a2["id"]]["provider"], got[a2["id"]]["provider_set"]), ("gmail", ""))
        self.assertEqual((got[a3["id"]]["provider"], got[a3["id"]]["provider_set"]), ("qq", ""))
        raw = self.req("GET", "/api/mail/accounts")[2]
        self.assertNotIn(b"<script>", raw)

    def test_home_card_and_drafts_carry_provider(self):
        g = self.gmail_box("boss@gmail.com")
        put_mail(g, make_mail("报价确认", ("张三", "zhangsan@example.com")))
        a = self.add_gmail("boss@gmail.com", name="Gmail 工作")
        self.sync_ok(a["id"])
        it = mail_pack.home_card()["items"][0]
        self.assertEqual(it["badge"], "Gmail 工作")
        self.assertEqual(it["mark"], {"text": "G", "color": "#d93025", "title": "Gmail"})
        st, r = self.js("GET", "/api/home/cards?ids=pack:mail:unread")
        self.assertIn('class="hc-mk"', r["cards"]["pack:mail:unread"]["html"])
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "x@y.cn", "subject": "s", "text": "t"})
        self.assertEqual(st, 200, r)
        st, r2 = self.js("GET", "/api/mail/draft?id=" + r["draft"]["id"])
        self.assertEqual(r2["draft"]["provider"], "gmail")


# ============================================================== 浏览器截图（有 playwright 才跑）
@unittest.skipIf(sync_playwright is None, "没有 playwright")
class BrowserTest(Base):
    def test_screenshots_desktop_and_mobile(self):
        os.makedirs(SHOTS, exist_ok=True)
        b1 = self.gmail_box("boss@gmail.com")
        b2 = self.gmail_box("biz.factory@gmail.com")
        put_mail(b1, make_mail("报价确认（12 月）", ("张三", "zhangsan@example.com"), "李四您好，附件是 12 月报价。",
                               html='<h3>12 月报价</h3><p>李四您好：</p><table border=1><tr><td>样品 A</td><td>7820</td></tr></table>'
                                    '<img src="https://tracker.example/p.gif"><p><a href="https://example.com">官网</a></p>',
                               att=("报价单.xlsx", b"PK..")))
        put_mail(b1, make_mail("周会纪要", ("李经理", "lisi@example.com"), "本周会议纪要见正文"), seen=True)
        put_mail(b2, make_mail("发货通知 #2093", ("物流部", "ship@factory.cn"), "您的货物已发出"))
        a1 = self.add_gmail("boss@gmail.com", name="Gmail 工作")
        a2 = self.add_gmail("biz.factory@gmail.com", pw="abcdefghijklmnop", name="Gmail 工厂")
        self.sync_ok(a1["id"])
        self.sync_ok(a2["id"])
        SERVERS["imap.qq.com"] = {"12345@qq.com": new_box("right")}
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "qq", "user": "12345@qq.com",
                                                          "password": "wrong", "name": "QQ"})
        sync.run_now(r["account"]["id"])
        if os.path.exists("/usr/bin/chromium"):
            exe = "/usr/bin/chromium"
        else:
            exe = None
        with sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                ctx = br.new_context(viewport=vp, device_scale_factor=1 if name == "desktop" else 2)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto("http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1" % self.port)
                pg.wait_for_selector(".wbm-row", timeout=10000)
                pg.screenshot(path=os.path.join(SHOTS, "mail-%s-inbox.png" % name), full_page=False)
                self.assertEqual(pg.locator(".wbm-row").count(), 3)
                self.assertEqual(pg.locator(".wbm-row.unread").count(), 2 if name == "desktop" else 1, "桌面打开过一封，已读")
                self.assertTrue(pg.locator(".wbm-alert").count() >= 1, "QQ 认证失败要有提示")
                pg.locator(".wbm-row", has_text="报价确认").click()
                pg.wait_for_selector("#wbmRdMask.open iframe.wbm-frame", timeout=10000)
                pg.wait_for_timeout(800)
                fr = pg.frame_locator("iframe.wbm-frame")
                self.assertIn("12 月报价", fr.locator("body").inner_text())
                self.assertEqual(pg.locator("#wbmShowImg").count(), 1)
                self.assertEqual(pg.locator(".wbm-attf").count(), 1)
                pg.screenshot(path=os.path.join(SHOTS, "mail-%s-read.png" % name))
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(500)
                pg.locator("#wbmTabs a[data-tab=accounts]").click()
                pg.wait_for_selector(".wbm-card", timeout=5000)
                pg.screenshot(path=os.path.join(SHOTS, "mail-%s-accounts.png" % name), full_page=True)
                pg.locator("#wbmAdd").click()
                pg.wait_for_selector("#wbmAcMask.open #wbmFPreset", timeout=5000)
                pg.wait_for_timeout(500)
                pg.screenshot(path=os.path.join(SHOTS, "mail-%s-add.png" % name))
                self.assertEqual(errs, [], errs)
                ctx.close()
            br.close()


# ============================================================== 两级 chip 浏览器用例（11 个 Gmail + 1 个 QQ）
GMAILS = [("demo2021@gmail.com", "demo2021@gmail.com", 7), ("carol@gmail.com", "carol", 6),
          ("demo477@gmail.com", "demo477", 3), ("demo919@gmail.com", "demo919", 1),
          ("carol666@gmail.com", "carol666", 2), ("carol1987@gmail.com", "carol1987", 2),
          ("carol888@gmail.com", "carol888", 1), ("demo520@gmail.com", "demo520", 4),
          ("dana.demo@gmail.com", "dana.demo", 2), ("demo218@gmail.com", "demo218", 3),
          ("office.sales@gmail.com", "office.sales", 1)]


@unittest.skipIf(sync_playwright is None, "没有 playwright")
class ProviderBrowserTest(Base):
    def seed12(self):
        ids = {}
        for i, (user, name, n) in enumerate(GMAILS):
            box = self.gmail_box(user)
            for k in range(n):
                put_mail(box, make_mail("%s 的第 %d 封" % (name.split("@")[0], k + 1), ("客户%d" % k, "c%d@x.cn" % k), "正文"),
                         idate=time.time() - (i * 10 + k) * 60)
            a = self.add_gmail(user, name=name)
            self.sync_ok(a["id"])
            ids[user] = a["id"]
        SERVERS["imap.qq.com"] = {"12345@qq.com": new_box("qq-code")}
        for k in range(3):
            put_mail(SERVERS["imap.qq.com"]["12345@qq.com"], make_mail("QQ 通知 %d" % (k + 1), ("腾讯", "t@qq.com"), "QQ 正文"),
                     idate=time.time() - (5 + k) * 60)
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "qq", "user": "12345@qq.com",
                                                          "password": "qq-code", "name": "QQ邮箱"})
        self.assertEqual(st, 200, r)
        self.sync_ok(r["account"]["id"])
        ids["qq"] = r["account"]["id"]
        return ids

    def check_fit(self, pg, where):
        """页面没有横向溢出；chip 里的名字和数字没被截断；徽标是方块、字在里面。"""
        bad = pg.evaluate("""() => {
          const out = [];
          const de = document.documentElement;
          if (de.scrollWidth > de.clientWidth + 1) out.push('page ' + de.scrollWidth + '>' + de.clientWidth);
          document.querySelectorAll('#wbmPChips .chip, #wbmChips .chip').forEach(c => {
            if (c.scrollWidth > c.clientWidth + 1) out.push('chip ' + c.textContent);
            c.querySelectorAll('.wbm-cn').forEach(n => { if (n.scrollWidth > n.clientWidth + 1) out.push('name ' + n.textContent); });
          });
          document.querySelectorAll('.wbm-pv').forEach(p => {
            const r = p.getBoundingClientRect();
            if (r.width && (Math.abs(r.width - 16) > 1 || Math.abs(r.height - 16) > 1 || p.scrollWidth > p.clientWidth + 1)) out.push('pv ' + p.textContent + ' ' + r.width + 'x' + r.height);
          });
          return out;
        }""")
        self.assertEqual(bad, [], where)

    def chips(self, pg, sel):
        return pg.evaluate("(s) => Array.from(document.querySelectorAll(s + ' .chip')).map(c => ({t: c.querySelector('.wbm-cn') ? c.querySelector('.wbm-cn').textContent : c.textContent, "
                           "pv: c.querySelector('.wbm-pv') ? c.querySelector('.wbm-pv').textContent : '', title: c.title, on: c.classList.contains('on'), "
                           "n: c.querySelector('i') ? c.querySelector('i').textContent : '', top: c.offsetTop}))", sel)

    def test_two_level_chips_desktop_and_mobile(self):
        os.makedirs(SHOTS, exist_ok=True)
        ids = self.seed12()
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        with sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                ctx = br.new_context(viewport=vp, device_scale_factor=1 if name == "desktop" else 2)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                # 两轮各自从「全都未读」开始（桌面那轮打开过一封）
                st, r = self.js("POST", "/api/mail/read", {"ids": [x["id"] for x in self.list_items()["items"]], "read": False})
                self.assertEqual(st, 200, r)
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                url = "http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1" % self.port
                pg.goto(url)
                pg.wait_for_selector("#wbmPChips .chip", timeout=10000)
                # 第一排：全部 35 / Gmail 32 / QQ 3
                row1 = self.chips(pg, "#wbmPChips")
                self.assertEqual([(c["t"].strip(), c["pv"], c["n"]) for c in row1],
                                 [("全部35", "", "35"), ("Gmail", "G", "32"), ("QQ", "Q", "3")])
                self.assertTrue(row1[0]["on"])
                # 第二排（全部）：12 个账号，Gmail 在前、QQ 在后，中间一条分隔线；名字去掉 @gmail.com，完整地址在 title
                row2 = self.chips(pg, "#wbmChips")
                self.assertEqual(len(row2), 12)
                self.assertEqual([c["pv"] for c in row2], ["G"] * 11 + ["Q"])
                self.assertEqual(row2[0]["t"], "demo2021")
                self.assertIn("demo2021@gmail.com", row2[0]["title"])
                self.assertEqual(row2[11]["t"], "QQ邮箱")
                self.assertEqual(pg.locator("#wbmChips .wbm-csep").count(), 1)
                self.assertEqual(pg.locator("#wbmChips .chip .wbm-dot").count(), 12, "账号色点保留")
                if name == "mobile":
                    # 手机：两排都是一行、横向滚动，不换行
                    tops = {c["top"] for c in row2}
                    self.assertEqual(len(tops), 1, "第二排不换行")
                    sw = pg.evaluate("() => { const e = document.getElementById('wbmChips'); return [e.scrollWidth, e.clientWidth, getComputedStyle(e).overflowX]; }")
                    self.assertGreater(sw[0], sw[1])
                    self.assertEqual(sw[2], "auto")
                    self.assertEqual(pg.locator(".wbm-row .wbm-acc .wbm-pv").first.is_visible(), True, "手机列表行只显示徽标")
                    self.assertEqual(pg.locator(".wbm-row .wbm-acc .wbm-an").first.is_visible(), False)
                self.check_fit(pg, name + " all")
                self.assertEqual(pg.locator(".wbm-row").count(), 20)
                pg.screenshot(path=os.path.join(SHOTS, "prov-%s-all.png" % name))
                if name == "mobile":
                    pg.evaluate("() => { document.getElementById('wbmChips').scrollLeft = 99999; }")
                    pg.wait_for_timeout(200)
                    pg.screenshot(path=os.path.join(SHOTS, "prov-mobile-all-scrolled.png"))
                # 选 Gmail：第二排只剩 11 个 Gmail，没有分隔线；列表全是 G
                pg.locator("#wbmPChips .chip[data-prov=gmail]").click()
                pg.wait_for_function("() => document.querySelectorAll('#wbmChips .chip').length === 11")
                pg.wait_for_function("() => [...document.querySelectorAll('.wbm-row .wbm-acc .wbm-pv')].every(e => e.textContent === 'G')")
                self.assertEqual(pg.locator("#wbmChips .wbm-csep").count(), 0)
                self.assertTrue(self.chips(pg, "#wbmPChips")[1]["on"])
                self.check_fit(pg, name + " gmail")
                pg.screenshot(path=os.path.join(SHOTS, "prov-%s-gmail.png" % name))
                # 选一个 Gmail 账号，再点一次取消
                pg.locator("#wbmChips .chip[data-acct='%s']" % ids["demo477@gmail.com"]).click()
                pg.wait_for_function("() => document.querySelectorAll('.wbm-row').length === 3")
                pg.locator("#wbmChips .chip[data-acct='%s']" % ids["demo477@gmail.com"]).click()
                pg.wait_for_function("() => document.querySelectorAll('.wbm-row').length === 20")
                # 选 QQ：只有一个账号，第二排不显示；列表全是 QQ
                pg.locator("#wbmPChips .chip[data-prov=qq]").click()
                pg.wait_for_function("() => document.querySelectorAll('.wbm-row').length === 3")
                self.assertEqual(pg.locator("#wbmChips .chip").count(), 0)
                self.assertFalse(pg.locator("#wbmChips").is_visible())
                self.assertEqual(set(pg.locator(".wbm-row .wbm-acc .wbm-pv").all_text_contents()), {"Q"})
                self.check_fit(pg, name + " qq")
                pg.screenshot(path=os.path.join(SHOTS, "prov-%s-qq.png" % name))
                # 记住选择：刷新后还是 QQ
                pg.reload()
                pg.wait_for_selector("#wbmPChips .chip.on[data-prov=qq]", timeout=10000)
                pg.wait_for_function("() => document.querySelectorAll('.wbm-row').length === 3")
                # 读信弹窗有徽标
                pg.locator(".wbm-row").first.click()
                pg.wait_for_selector("#wbmRdMask.open #wbmRdMeta .wbm-pv", timeout=10000)
                self.assertEqual(pg.locator("#wbmRdMeta .wbm-pv").text_content(), "Q")
                pg.wait_for_timeout(500)
                pg.screenshot(path=os.path.join(SHOTS, "prov-%s-read.png" % name))
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(500)
                # 账号页：每张卡片有徽标；编辑表单有「分组」
                pg.locator("#wbmTabs a[data-tab=accounts]").click()
                pg.wait_for_selector(".wbm-card", timeout=5000)
                self.assertEqual(pg.locator(".wbm-card .wbm-card-t .wbm-pv").count(), 12)
                self.check_fit(pg, name + " accounts")
                pg.screenshot(path=os.path.join(SHOTS, "prov-%s-accounts.png" % name))
                if name == "desktop":
                    # 手动把一个 Gmail 改分组到 QQ → 第一排计数跟着变；再改回自动
                    card = pg.locator(".wbm-card[data-id='%s']" % ids["dana.demo@gmail.com"])
                    card.locator("button[data-act=edit]").click()
                    pg.wait_for_selector("#wbmAcMask.open #wbmFProv", timeout=5000)
                    self.assertIn("自动（识别为 Gmail）", pg.locator("#wbmFProv option").first.text_content())
                    pg.select_option("#wbmFProv", "qq")
                    pg.wait_for_timeout(300)
                    pg.screenshot(path=os.path.join(SHOTS, "prov-desktop-edit-group.png"))
                    pg.locator("#wbmAcSave").click()
                    pg.wait_for_function("() => !document.getElementById('wbmAcMask').classList.contains('open')")
                    self.assertEqual(store.account(ids["dana.demo@gmail.com"])["provider_set"], "qq")
                    pg.wait_for_selector(".wbm-card[data-id='%s'] .wbm-card-t .wbm-pv:text('Q')" % ids["dana.demo@gmail.com"], timeout=5000)
                    # 停用 / 启用开关不丢分组
                    pg.locator(".wbm-card[data-id='%s'] .wbm-sw" % ids["dana.demo@gmail.com"]).click()
                    pg.wait_for_timeout(600)
                    self.assertEqual(store.account(ids["dana.demo@gmail.com"])["provider_set"], "qq")
                    self.assertFalse(store.account(ids["dana.demo@gmail.com"])["enabled"])
                    pg.locator("#wbmTabs a[data-tab=inbox]").click()
                    pg.wait_for_function("() => { const c = document.querySelector('#wbmPChips .chip[data-prov=qq]'); return c && c.querySelector('i') && c.querySelector('i').textContent === '4'; }")   # QQ 2 封未读（读过一封）+ dana.demo 2 封
                    self.assertEqual(pg.locator("#wbmChips .chip").count(), 2, "QQ 组现在两个账号，第二排出现")
                    pg.screenshot(path=os.path.join(SHOTS, "prov-desktop-qq-manual.png"))
                    # 改回自动、重新启用
                    acct = store.account(ids["dana.demo@gmail.com"])
                    store.put_account(dict(acct, provider_set="", enabled=True))
                self.assertEqual(errs, [], errs)
                ctx.close()
            # 首页卡片：徽标
            ctx = br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
            ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
            pg = ctx.new_page()
            pg.goto("http://127.0.0.1:%d/?_wb_player_frame=1" % self.port)
            try:
                el = pg.locator("[data-card='pack:mail:unread']")
                el.wait_for(state="attached", timeout=10000)
                el.scroll_into_view_if_needed()   # 首页卡片进视口才取数据
                pg.wait_for_selector("[data-card='pack:mail:unread'] .hc-mk", timeout=10000)
                pg.wait_for_timeout(300)
                el.screenshot(path=os.path.join(SHOTS, "prov-mobile-home-card.png"))
                self.assertIn(pg.locator("[data-card='pack:mail:unread'] .hc-mk").first.text_content(), ("G", "Q"))
            finally:
                ctx.close()
            br.close()


if __name__ == "__main__":
    unittest.main()
