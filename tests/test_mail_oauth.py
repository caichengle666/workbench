import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 邮箱「用 Google 登录」（OAuth2 + PKCE + IMAP XOAUTH2）测试：本地假 Google（授权页 / token / userinfo / revoke）+ 假 IMAP。
# 运行数据写临时目录：test_mail_pack 导入时就设好 WB_STATE_DIR（必须在 import app 之前）。
import tests.test_mail_pack as T   # noqa: E402  （只导入模块，不把它的 TestCase 拉进本文件）

import base64
import contextlib
import hashlib
import imaplib
import io
import json
import os
import re
import secrets
import stat
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlparse

import app
from packs.mail import oauth, store, sync, views, wizard
from wbcore import legal
from packs.mail import pack as mail_pack

CID = "1234567890-testclient.apps.googleusercontent.com"
CSECRET = "GOCSPX-TestClientSecret-0123456789"


# ============================================================== 假 Google
G = {}


def g_reset():
    G.clear()
    G.update(codes={}, refresh={}, access={}, revoked=[], token_calls=[], userinfo_calls=0, fail_token=None,
             revoke_status=200, omit_id_token=False, scope="https://mail.google.com/ openid email",
             no_refresh=False, imap_reject=set())


def _tok(prefix):
    return prefix + secrets.token_urlsafe(24)


def g_issue_code(email, params):
    """模拟用户在 Google 授权页选了 email 并同意：记下 code 绑定的 client / redirect / PKCE challenge。"""
    code = _tok("4/0code-")
    G["codes"][code] = {"email": email, "client_id": params["client_id"], "redirect_uri": params["redirect_uri"],
                        "challenge": params["code_challenge"], "method": params["code_challenge_method"],
                        "scope": params["scope"]}
    return code


def _jwt(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")   # noqa: E731
    return enc({"alg": "RS256", "typ": "JWT"}) + "." + enc(claims) + ".sig"


class GHandler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _j(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/auth":   # 授权页：直接「选」G["auth_email"] 并同意，302 回 redirect_uri
            code = g_issue_code(G.get("auth_email") or "pop.user@gmail.com", q)
            self.send_response(302)
            self.send_header("Location", q["redirect_uri"] + "?" + urlencode({"state": q["state"], "code": code,
                                                                              "scope": q["scope"]}))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if u.path == "/userinfo":
            G["userinfo_calls"] += 1
            tok = self.headers.get("Authorization", "")[7:]
            who = G["access"].get(tok)
            if not who:
                return self._j({"error": "invalid_token"}, 401)
            return self._j({"sub": "1", "email": who[0], "email_verified": True})
        self._j({"error": "not_found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        f = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
        if self.path == "/revoke":
            G["revoked"].append(f.get("token"))
            G["refresh"].pop(f.get("token"), None)
            return self._j({}, G["revoke_status"])
        if self.path != "/token":
            return self._j({"error": "not_found"}, 404)
        G["token_calls"].append(f.get("grant_type"))
        if G["fail_token"]:
            st, body = G["fail_token"]
            return self._j(body, st)
        if f.get("client_id") != CID or f.get("client_secret") != CSECRET:
            return self._j({"error": "invalid_client", "error_description": "The OAuth client was not found."}, 401)
        if f.get("grant_type") == "authorization_code":
            c = G["codes"].pop(f.get("code"), None)   # 授权码一次性
            if not c or c["redirect_uri"] != f.get("redirect_uri"):
                return self._j({"error": "invalid_grant" if not c else "redirect_uri_mismatch"}, 400)
            ver = f.get("code_verifier") or ""
            calc = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).decode().rstrip("=")
            if c["method"] != "S256" or calc != c["challenge"]:
                return self._j({"error": "invalid_grant", "error_description": "Invalid code verifier."}, 400)
            at, rt = _tok("ya29.acc-"), _tok("1//ref-")
            G["access"][at] = (c["email"], time.time() + 3600)
            G["refresh"][rt] = c["email"]
            out = {"access_token": at, "expires_in": 3599, "token_type": "Bearer", "scope": G["scope"]}
            if not G["no_refresh"]:
                out["refresh_token"] = rt
            if not G["omit_id_token"]:
                out["id_token"] = _jwt({"iss": "https://accounts.google.com", "aud": CID, "email": c["email"],
                                        "email_verified": True})
            return self._j(out)
        if f.get("grant_type") == "refresh_token":
            who = G["refresh"].get(f.get("refresh_token"))
            if not who:
                return self._j({"error": "invalid_grant", "error_description": "Token has been expired or revoked."}, 400)
            at = _tok("ya29.acc-")
            G["access"][at] = (who, time.time() + 3600)
            return self._j({"access_token": at, "expires_in": 3599, "scope": G["scope"], "token_type": "Bearer"})
        self._j({"error": "unsupported_grant_type"}, 400)


class FakeIMAPOAuth(T.FakeIMAP):
    """在 test_mail_pack 的假 IMAP 上加 AUTHENTICATE XOAUTH2：令牌必须是假 Google 发的、没过期、属于这个邮箱。"""
    def authenticate(self, mech, cb):
        T.FakeIMAP.log.append(("auth", self.host, mech))
        if mech != "XOAUTH2":
            raise imaplib.IMAP4.error(b"unsupported mechanism")
        raw = cb(b"")
        raw = raw.encode() if isinstance(raw, str) else raw
        m = re.fullmatch(rb"user=([^\x01]+)\x01auth=Bearer ([^\x01]+)\x01\x01", raw)
        if not m:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid SASL")
        user, tok = m.group(1).decode(), m.group(2).decode()
        who = G["access"].get(tok)
        T.FakeIMAP.log.append(("xoauth2", user, tok))
        if not who or who[0] != user or who[1] < time.time() or tok in G["imap_reject"]:
            # 按 RFC 7628：服务器先回 base64 JSON 错误，客户端回空行
            assert cb(b'{"status":"401","schemes":"Bearer","scope":"https://mail.google.com/"}') in (b"", "")
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        box = T.SERVERS.get(self.host, {}).get(user)
        if not box:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] no mailbox")
        box["logins"] += 1
        self.box = box
        return "OK", [b"Success"]


class FakeReq(object):
    def __init__(self, headers):
        self.headers = headers


# ============================================================== 夹具
class OAuthBase(T.Base):
    @classmethod
    def setUpClass(cls):
        super(OAuthBase, cls).setUpClass()
        cls.imap2 = patch.object(imaplib, "IMAP4_SSL", FakeIMAPOAuth)
        cls.imap2.start()
        cls.g = ThreadingHTTPServer(("127.0.0.1", 0), GHandler)
        threading.Thread(target=cls.g.serve_forever, daemon=True).start()
        gb = "http://127.0.0.1:%d" % cls.g.server_port
        cls.gbase = gb
        cls.url_patch = [patch.object(oauth, "AUTH_URL", gb + "/auth"), patch.object(oauth, "TOKEN_URL", gb + "/token"),
                         patch.object(oauth, "USERINFO_URL", gb + "/userinfo"), patch.object(oauth, "REVOKE_URL", gb + "/revoke")]
        for p in cls.url_patch:
            p.start()

    @classmethod
    def tearDownClass(cls):
        for p in cls.url_patch:
            p.stop()
        cls.g.shutdown()
        cls.g.server_close()
        cls.imap2.stop()
        super(OAuthBase, cls).tearDownClass()

    def setUp(self):
        super(OAuthBase, self).setUp()
        g_reset()
        oauth.save_client(clear=True)
        with oauth._lock:
            oauth._states.clear()
            oauth._tokens.clear()

    # ---- helpers ----
    def configure(self):
        st, r = self.js("POST", "/api/mail/settings", {"google_client_id": CID, "google_client_secret": CSECRET})
        self.assertEqual(st, 200, r)
        self.assertTrue(r["google"]["configured"])
        return r

    def start(self, account="", mode="popup", headers=None):
        st, r = self.js("POST", "/api/mail/oauth/start", {"account": account, "mode": mode}, headers=headers)
        self.assertEqual(st, 200, r)
        u = urlparse(r["url"])
        return {k: v[0] for k, v in parse_qs(u.query).items()}, r["url"]

    def callback(self, params, cookie=None, extra=None, raw=False):
        h = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        if cookie is not None:
            h["Cookie"] = cookie
        q = dict(params)
        q.update(extra or {})
        st, hd, body = self.req("GET", oauth.CALLBACK_PATH + "?" + urlencode(q), headers=h, auth=cookie is None, xwb=False)
        return st, hd, body.decode("utf-8", "replace")

    def page_data(self, html):
        m = re.search(r'<script type="application/json" id="d">(.*?)</script>', html, re.S)
        self.assertTrue(m, html[:300])
        return json.loads(m.group(1))

    def login(self, email, account="", mode="popup"):
        p, _ = self.start(account, mode)
        code = g_issue_code(email, p)
        st, hd, html = self.callback({"state": p["state"], "code": code})
        self.assertEqual(st, 200)
        d = self.page_data(html)
        self.assertTrue(d["ok"], d)
        return d, html, hd

    def acct_by(self, email):
        return next(a for a in store.accounts() if a["user"] == email)


# ============================================================== 测试
class ClientConfigTest(OAuthBase):
    def test_unconfigured_hint_then_configure_secret_hidden(self):
        st, r = self.js("GET", "/api/mail/accounts")
        self.assertFalse(r["google"]["configured"])
        self.assertEqual(r["google"]["client_id"], "")
        st, r = self.js("POST", "/api/mail/oauth/start", {})
        self.assertEqual(st, 400)
        self.assertTrue(r.get("need_setup"))
        self.assertIn("设置", r["msg"])
        for bad in ({"google_client_id": "not-a-client"}, {"google_client_id": CID, "google_client_secret": "has space x"},
                    {"google_client_id": 123}):
            self.assertEqual(self.js("POST", "/api/mail/settings", bad)[0], 400, bad)
        r = self.configure()
        self.assertEqual(r["google"]["client_id"], CID)
        self.assertTrue(r["google"]["has_secret"])
        self.assertNotIn(CSECRET, json.dumps(r))
        st, hd, raw = self.req("GET", "/api/mail/accounts")
        self.assertNotIn(CSECRET.encode(), raw)
        self.assertIn(b'"has_secret": true', raw)
        # 留空不改；只改 ID
        st, r = self.js("POST", "/api/mail/settings", {"google_client_id": CID, "google_client_secret": ""})
        self.assertTrue(r["google"]["configured"])
        self.assertEqual(oauth.client_secret(), CSECRET)
        # 存储：密钥在 secrets.json（0600），accounts.json 只有 ID
        sp = os.path.join(store.root(), "secrets.json")
        self.assertEqual(stat.S_IMODE(os.stat(sp).st_mode), 0o600)
        with open(sp) as f:
            self.assertIn(CSECRET, f.read())
        with open(os.path.join(store.root(), "accounts.json")) as f:
            txt = f.read()
        self.assertIn(CID, txt)
        self.assertNotIn(CSECRET, txt)
        # 清除
        st, r = self.js("POST", "/api/mail/settings", {"google_clear": True})
        self.assertFalse(r["google"]["configured"])
        self.assertEqual(oauth.client_secret(), "")
        # 备份：secrets.json 归密钥类
        from wbcore import backup
        self.assertEqual(dict(backup._pack_decls()).get("data/mail/secrets.json"), "secrets")

    def test_redirect_uri_derivation(self):
        prod = "https://wb.example.org/api/mail/oauth/callback"
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "wb.example.org", "X-Forwarded-Proto": "https"})), prod)
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "localhost:8000", "X-Forwarded-Host": "wb.example.org, proxy",
                                                     "X-Forwarded-Proto": "https,http"})), prod)
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "wb.example.org", "CF-Visitor": '{"scheme":"https"}'})), prod)
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "wb.example.org:443", "X-Forwarded-Proto": "https"})), prod)
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "127.0.0.1:8000"})), "http://127.0.0.1:8000/api/mail/oauth/callback")
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "evil.com/x?"})), "")
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "a b"})), "")
        self.assertEqual(oauth.redirect_uri(FakeReq({"Host": "x.com", "X-Forwarded-Proto": "gopher"})),
                         "http://x.com/api/mail/oauth/callback")
        # 接口：设置页看到的回调地址按请求的外部地址推导；http 非本机给警告
        st, r = self.js("GET", "/api/mail/accounts", headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "wb.example.org"})
        self.assertEqual(r["google"]["redirect_uri"], prod)
        self.assertEqual(r["google"]["warn"], "")
        st, r = self.js("GET", "/api/mail/accounts", headers={"X-Forwarded-Host": "192.168.1.9:8000"})
        self.assertEqual(r["google"]["redirect_uri"], "http://192.168.1.9:8000/api/mail/oauth/callback")
        self.assertIn("https", r["google"]["warn"])
        # 授权地址里的 redirect_uri 也一样
        self.configure()
        p, _ = self.start(headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "wb.example.org"})
        self.assertEqual(p["redirect_uri"], prod)


class FlowTest(OAuthBase):
    def test_start_params_state_pkce(self):
        self.configure()
        p, url = self.start()
        self.assertTrue(url.startswith(self.gbase + "/auth?"))
        self.assertEqual(p["response_type"], "code")
        self.assertEqual(p["client_id"], CID)
        self.assertEqual(p["scope"], "https://mail.google.com/ openid email")
        self.assertEqual(p["access_type"], "offline")
        self.assertEqual(p["prompt"], "consent select_account")
        self.assertEqual(p["code_challenge_method"], "S256")
        self.assertEqual(p["redirect_uri"], "http://127.0.0.1:%d/api/mail/oauth/callback" % self.port)
        self.assertGreaterEqual(len(p["state"]), 40)
        st = oauth._states[p["state"]]
        self.assertTrue(43 <= len(st["verifier"]) <= 128)
        calc = base64.urlsafe_b64encode(hashlib.sha256(st["verifier"].encode()).digest()).decode().rstrip("=")
        self.assertEqual(p["code_challenge"], calc)
        self.assertNotIn(st["verifier"], url, "verifier 不出现在授权地址")
        p2, _ = self.start()
        self.assertNotEqual(p["state"], p2["state"])
        # 发起要登录 + X-WB + 同源
        self.assertEqual(self.req("POST", "/api/mail/oauth/start", {}, auth=False)[0], 401)
        self.assertEqual(self.req("POST", "/api/mail/oauth/start", {}, xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/mail/oauth/start", {}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/mail/oauth/start", {}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.js("POST", "/api/mail/oauth/start", {"account": "a00000000"})[0], 404)

    def test_pkce_wrong_verifier_rejected(self):
        self.configure()
        p, _ = self.start()
        code = g_issue_code("a@gmail.com", p)
        with oauth._lock:
            oauth._states[p["state"]]["verifier"] = "x" * 64   # 模拟被调包：Google 端校验 S256 不过
        st, hd, html = self.callback({"state": p["state"], "code": code})
        d = self.page_data(html)
        self.assertFalse(d["ok"])
        self.assertIn("授权码无效", d["msg"])
        self.assertEqual(store.accounts(), [])

    def test_login_creates_account_syncs_with_xoauth2_relogin_and_two_gmails(self):
        self.configure()
        b1 = self.gmail_box("boss@gmail.com", pw="never-used")
        T.put_mail(b1, T.make_mail("报价", ("张三", "w@x.cn"), "7820"))
        b2 = self.gmail_box("biz.factory@gmail.com", pw="never-used")
        T.put_mail(b2, T.make_mail("发货通知", ("物流", "s@f.cn"), "已发出"))
        d, html, hd = self.login("boss@gmail.com")
        self.assertIn("已添加 boss@gmail.com", d["msg"])
        self.assertEqual(d["mode"], "popup")
        # 回调页：postMessage 只给同源 opener、BroadcastChannel、CSP nonce、不缓存、不带 referrer
        self.assertIn("o=location.origin", html)
        self.assertIn("window.opener.postMessage(d,o)", html)
        self.assertNotIn("postMessage(d,'*')", html)
        self.assertIn("BroadcastChannel('wbm-oauth')", html)
        nonce = re.search(r"script-src 'nonce-([^']+)'", hd["content-security-policy"]).group(1)
        self.assertIn('<script nonce="%s">' % nonce, html)
        self.assertIn("frame-ancestors 'none'", hd["content-security-policy"])
        self.assertEqual(hd["referrer-policy"], "no-referrer")
        self.assertEqual(hd["cache-control"], "no-store")
        a1 = self.acct_by("boss@gmail.com")
        self.assertEqual(a1["auth"], "oauth")
        self.assertEqual((a1["preset"], a1["host"], a1["port"], a1["security"]), ("gmail", "imap.gmail.com", 993, "ssl"))
        self.assertEqual(d["id"], a1["id"])
        self.assertEqual(G["userinfo_calls"], 0, "有 id_token 就不用 userinfo")
        rt1 = store.get_oauth(a1["id"])["refresh_token"]
        self.assertTrue(rt1.startswith("1//ref-"))
        self.assertEqual(store.get_secret(a1["id"]), "")
        # 同步：走 XOAUTH2，不用密码登录
        self.sync_ok(a1["id"])
        self.assertEqual([x["subject"] for x in self.list_items()["items"]], ["报价"])
        self.assertIn(("auth", "imap.gmail.com", "XOAUTH2"), T.FakeIMAP.log)
        self.assertFalse([x for x in T.FakeIMAP.log if x[0] == "login"], "Google 登录的账号不走 LOGIN")
        st, r = self.js("GET", "/api/mail/accounts")
        pa = r["accounts"][0]
        self.assertEqual((pa["auth"], pa["auth_label"], pa["token"], pa["has_secret"]), ("oauth", "Google 登录", "ok", True))
        # 同一邮箱再登录 = 只更新令牌（账号 id、缓存不变）
        G["omit_id_token"] = True   # 这次走 userinfo 取邮箱
        d, _, _ = self.login("boss@gmail.com", account=a1["id"])
        self.assertIn("已重新登录", d["msg"])
        self.assertEqual(G["userinfo_calls"], 1)
        self.assertEqual(len(store.accounts()), 1)
        self.assertEqual(self.acct_by("boss@gmail.com")["id"], a1["id"])
        self.assertNotEqual(store.get_oauth(a1["id"])["refresh_token"], rt1)
        self.assertEqual(len(self.list_items()["items"]), 1, "重新登录不清缓存")
        # 第二个 Gmail：独立账号、独立令牌
        G["omit_id_token"] = False
        self.login("biz.factory@gmail.com")
        self.assertEqual(len(store.accounts()), 2)
        a2 = self.acct_by("biz.factory@gmail.com")
        self.assertNotEqual(store.get_oauth(a1["id"])["refresh_token"], store.get_oauth(a2["id"])["refresh_token"])
        self.sync_ok(a2["id"])
        self.assertEqual(sorted(x["subject"] for x in self.list_items()["items"]), ["发货通知", "报价"])
        users = [(x[1], G["access"][x[2]][0]) for x in T.FakeIMAP.log if x[0] == "xoauth2"]
        self.assertTrue(all(u == owner for u, owner in users), "每个账号用自己的令牌")
        # 编辑 Google 登录的账号：能改显示名，邮箱地址改不了，没有密码
        st, r = self.js("POST", "/api/mail/account/save", {"id": a2["id"], "kind": "imap", "preset": "gmail",
                                                          "user": "hacker@gmail.com", "name": "Gmail 工厂", "password": "x"})
        self.assertEqual(st, 200, r)
        a2b = self.acct_by("biz.factory@gmail.com")
        self.assertEqual((a2b["name"], a2b["auth"]), ("Gmail 工厂", "oauth"))
        self.assertTrue(store.get_oauth(a2["id"]).get("refresh_token"))
        self.assertEqual(store.get_secret(a2["id"]), "")
        # 浏览器不能自己造 Google 登录账号
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "gmail", "user": "z@gmail.com", "auth": "oauth"})
        self.assertEqual(st, 400)
        # 测试连接（存着的令牌）
        st, r = self.js("POST", "/api/mail/account/test", {"id": a1["id"]})
        self.assertTrue(r["ok"], r)

    def test_password_gmail_converted_by_google_login(self):
        self.configure()
        self.gmail_box("boss@gmail.com")
        a = self.add_gmail("boss@gmail.com", name="老账号")
        self.assertTrue(store.get_secret(a["id"]))
        d, _, _ = self.login("boss@gmail.com")
        self.assertIn("改为用 Google 登录", d["msg"])
        self.assertEqual(len(store.accounts()), 1)
        b = self.acct_by("boss@gmail.com")
        self.assertEqual((b["id"], b["name"], b["auth"]), (a["id"], "老账号", "oauth"))
        self.assertEqual(store.get_secret(a["id"]), "", "应用专用密码被替换掉")

    def test_state_wrong_expired_replay_session_and_errors(self):
        self.configure()
        p, _ = self.start()
        code = g_issue_code("a@gmail.com", p)
        for bad in ("", "short", "x" * 60, "a<b>" * 10):
            st, hd, html = self.callback({"state": bad, "code": code})
            self.assertEqual(st, 200)
            self.assertFalse(self.page_data(html)["ok"])
        self.assertEqual(G["token_calls"], [], "state 不对时不去换令牌")
        # 别的会话（同一浏览器换了登录）不认
        app._SESSIONS["other-session"] = 4_000_000_000
        try:
            st, hd, html = self.callback({"state": p["state"], "code": code}, cookie="wb_sess=other-session")
            self.assertIn("会话", self.page_data(html)["msg"])
        finally:
            app._SESSIONS.pop("other-session", None)
        # 上面那次已经把 state 用掉了：重放不行
        st, hd, html = self.callback({"state": p["state"], "code": code})
        self.assertIn("已经用过", self.page_data(html)["msg"])
        # 正常一次成功，再重放同一个 state 失败
        p, _ = self.start()
        code = g_issue_code("a@gmail.com", p)
        self.assertTrue(self.page_data(self.callback({"state": p["state"], "code": code})[2])["ok"])
        self.assertFalse(self.page_data(self.callback({"state": p["state"], "code": code})[2])["ok"])
        self.assertEqual(len(store.accounts()), 1)
        # 过期
        p, _ = self.start()
        with oauth._lock:
            oauth._states[p["state"]]["exp"] = time.time() - 1
        d = self.page_data(self.callback({"state": p["state"], "code": g_issue_code("b@gmail.com", p)})[2])
        self.assertIn("过期", d["msg"])
        # 没登录工作台：内核挡住（401），state 不被消耗
        p, _ = self.start()
        st, hd, body = self.req("GET", oauth.CALLBACK_PATH + "?" + urlencode({"state": p["state"], "code": "x"}),
                                auth=False, xwb=False)
        self.assertEqual(st, 401)
        self.assertIn(p["state"], oauth._states)
        # 用户取消
        d = self.page_data(self.callback({"state": p["state"], "error": "access_denied"})[2])
        self.assertEqual((d["ok"], d["msg"]), (False, "你取消了 Google 登录"))
        self.assertNotIn(p["state"], oauth._states)
        # 没勾邮件权限
        G["scope"] = "openid email"
        p, _ = self.start()
        d = self.page_data(self.callback({"state": p["state"], "code": g_issue_code("c@gmail.com", p)})[2])
        self.assertIn("没勾选", d["msg"])
        G["scope"] = "https://mail.google.com/ openid email"
        # 没给 refresh token
        G["no_refresh"] = True
        p, _ = self.start()
        d = self.page_data(self.callback({"state": p["state"], "code": g_issue_code("c@gmail.com", p)})[2])
        self.assertIn("refresh token", d["msg"])
        G["no_refresh"] = False
        # 客户端密钥不对
        oauth.save_client(CID, "GOCSPX-wrong-secret-xx")
        p, _ = self.start()
        d = self.page_data(self.callback({"state": p["state"], "code": g_issue_code("c@gmail.com", p)})[2])
        self.assertIn("不认这个客户端", d["msg"])
        self.assertEqual(len(store.accounts()), 1)
        # 当前页跳转模式：回调页带 mode=page（页面脚本会跳回账号页）
        oauth.save_client(CID, CSECRET)
        p, _ = self.start(mode="page")
        d = self.page_data(self.callback({"state": p["state"], "code": g_issue_code("d@gmail.com", p)})[2])
        self.assertEqual((d["ok"], d["mode"]), (True, "page"))
        # state 数量有上限
        for _ in range(oauth.STATE_MAX + 5):
            oauth.begin("s", "http://x/cb")
        self.assertLessEqual(len(oauth._states), oauth.STATE_MAX)

    def test_cookie_samesite_lax_so_callback_carries_session(self):
        hdr = app.Handler.sess_cookie(types.SimpleNamespace(headers={"X-Forwarded-Proto": "https"}), "t")[1]
        self.assertIn("SameSite=Lax", hdr, "改成 Strict 的话从 Google 跳回来的顶层 GET 不带 cookie，回调要改成中转页")
        self.assertIn("Secure", hdr)


class TokenTest(OAuthBase):
    def setup_acct(self, email="boss@gmail.com"):
        self.configure()
        box = self.gmail_box(email, pw="never-used")
        T.put_mail(box, T.make_mail("第一封", ("甲", "a@x.cn"), "x"))
        self.login(email)
        return self.acct_by(email), box

    def test_refresh_before_expiry_and_cache(self):
        a, box = self.setup_acct()
        G["token_calls"][:] = []
        self.sync_ok(a["id"])
        self.assertEqual(G["token_calls"], [], "回调拿到的 access token 还新：不刷新")
        with oauth._lock:
            tok, _ = oauth._tokens[a["id"]]
            oauth._tokens[a["id"]] = (tok, time.time() + 30)   # 快过期
        self.sync_ok(a["id"])
        self.assertEqual(G["token_calls"], ["refresh_token"])
        self.sync_ok(a["id"])
        self.assertEqual(G["token_calls"], ["refresh_token"], "新的 access token 缓存住")
        # 进程重启（内存没了）：用存着的 refresh token
        oauth.forget(a["id"])
        self.sync_ok(a["id"])
        self.assertEqual(G["token_calls"], ["refresh_token", "refresh_token"])
        # IMAP 拒了当前令牌：强制刷新一次再试，成功
        with oauth._lock:
            G["imap_reject"].add(oauth._tokens[a["id"]][0])
        T.put_mail(box, T.make_mail("第二封", ("乙", "b@x.cn"), "y"))
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(G["token_calls"][-1], "refresh_token")

    def _wait_keepalive(self):
        for _ in range(100):
            with sync._lock:
                if not sync._keepalive_running:
                    return
            time.sleep(0.05)
        self.fail("保活线程没结束")

    def test_keepalive_refreshes_idle_accounts(self):
        a, box = self.setup_acct()
        aid = a["id"]
        # 30 天内同步过：不保活
        self.sync_ok(aid)
        G["token_calls"][:] = []
        self.assertEqual(sync.keepalive(), [], "刚同步过：不需要保活")
        # 31 天后（停用 / 暂停了没在同步）：刷新一次
        later = time.time() + 31 * 86400
        self.assertEqual(sync.keepalive(later), [aid])
        self._wait_keepalive()
        self.assertEqual(G["token_calls"], ["refresh_token"])
        self.assertTrue(store.get_state(aid).get("_keepalive"))
        self.assertEqual(sync.keepalive(time.time() + 10 * 86400), [], "刚保活过")
        # Google 那边撤销：标需要重新登录，之后不再碰
        G["refresh"].clear()
        self.assertEqual(sync.keepalive(time.time() + 40 * 86400), [aid])
        self._wait_keepalive()
        self.assertEqual(sync.status_of(aid)["paused"], "reauth")
        n = len(G["token_calls"])
        self.assertEqual(sync.keepalive(time.time() + 80 * 86400), [])
        self.assertEqual(len(G["token_calls"]), n)

    def test_invalid_grant_needs_relogin_and_pauses(self):
        a, box = self.setup_acct()
        oauth.forget(a["id"])
        G["refresh"].clear()   # Google 那边撤销了授权
        ok, msg, n = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertIn("重新登录", msg)
        st = sync.status_of(a["id"])
        self.assertEqual((st["paused"], st["error_kind"]), ("reauth", "reauth"))
        self.assertFalse(sync.due(store.account(a["id"]), time.time() + 10 ** 6), "暂停：不再自动重试")
        calls = len(G["token_calls"])
        self.kick.stop()
        try:
            self.assertEqual(sync.kick(), [])
        finally:
            self.kick_mock = self.kick.start()
        self.assertEqual(len(G["token_calls"]), calls)
        st, r = self.js("GET", "/api/mail/accounts")
        pa = r["accounts"][0]
        self.assertEqual(pa["token"], "reauth")
        self.assertEqual(pa["status"]["error_label"], "需要重新登录")
        card = mail_pack.home_card()
        self.assertIn("同步出错", card["note"])
        # 重新登录：解除暂停、清掉错误
        self.login("boss@gmail.com", account=a["id"])
        st = sync.status_of(a["id"])
        self.assertEqual((st["paused"], st["last_error"]), ("", ""))
        self.assertEqual(self.js("GET", "/api/mail/accounts")[1]["accounts"][0]["token"], "ok")
        self.sync_ok(a["id"])
        # IMAP 拒绝、强制刷新后还拒 -> 需要重新登录
        oauth.forget(a["id"])
        orig = oauth.access_token

        def always_rejected(aid, force=False):
            t = orig(aid, force)
            G["imap_reject"].add(t)
            return t
        with patch.object(oauth, "access_token", always_rejected):
            ok, msg, n = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertEqual(sync.status_of(a["id"])["paused"], "reauth")

    def test_network_error_backs_off_not_paused(self):
        a, _ = self.setup_acct()
        oauth.forget(a["id"])
        with patch.object(oauth, "TOKEN_URL", "http://127.0.0.1:1/token"):
            ok, msg, n = sync.run_now(a["id"])
        self.assertFalse(ok)
        st = sync.status_of(a["id"])
        self.assertEqual(st["error_kind"], "network")
        self.assertEqual(st.get("paused") or "", "")
        self.assertGreater(st["next_at"], time.time())
        G["fail_token"] = (503, {"error": "backendError"})
        oauth.forget(a["id"])
        ok, msg, n = sync.run_now(a["id"])
        self.assertEqual(sync.status_of(a["id"])["error_kind"], "network")
        G["fail_token"] = None
        oauth.forget(a["id"])
        self.sync_ok(a["id"])

    def test_delete_revokes_and_drops_tokens(self):
        a, _ = self.setup_acct()
        rt = store.get_oauth(a["id"])["refresh_token"]
        st, r = self.js("POST", "/api/mail/account/delete", {"id": a["id"]})
        self.assertTrue(r["ok"])
        self.assertTrue(r["revoking"])
        oauth._revokers[-1].join(5)
        self.assertEqual(G["revoked"], [rt])
        self.assertEqual(store.get_oauth(a["id"]), {})
        self.assertNotIn(a["id"], oauth._tokens)
        with open(os.path.join(store.root(), "secrets.json")) as f:
            self.assertNotIn(rt, f.read())
        # 吊销失败不影响删除
        G["revoke_status"] = 500
        b, _ = self.setup_acct("second@gmail.com")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            st, r = self.js("POST", "/api/mail/account/delete", {"id": b["id"]})
            oauth._revokers[-1].join(5)
        self.assertTrue(r["ok"])
        self.assertIsNone(store.account(b["id"]))
        self.assertIn("吊销 Google 令牌没成功", buf.getvalue())


class LeakTest(OAuthBase):
    def test_secret_and_tokens_never_in_responses_or_logs(self):
        buf = io.StringIO()
        bodies = []
        with contextlib.redirect_stdout(buf):
            self.configure()
            box = self.gmail_box("boss@gmail.com", pw="never-used")
            T.put_mail(box, T.make_mail("hi", ("a", "a@b.c"), "x"))
            p, _ = self.start()
            code = g_issue_code("boss@gmail.com", p)
            st, hd, html = self.callback({"state": p["state"], "code": code})
            bodies.append(html + json.dumps(hd))
            a = self.acct_by("boss@gmail.com")
            self.sync_ok(a["id"])
            oauth.forget(a["id"])
            G["refresh"].clear()
            sync.run_now(a["id"])                     # invalid_grant 路径也打日志
            for path in ("/api/mail/accounts", "/api/mail/list", "/api/mail/status"):
                bodies.append(self.req("GET", path)[2].decode())
            bodies.append(self.req("POST", "/api/mail/settings", {"agent_read": False})[2].decode())
            bodies.append(self.req("POST", "/api/mail/account/test", {"id": a["id"]})[2].decode())
            bodies.append(self.req("POST", "/api/mail/sync", {"id": a["id"]})[2].decode())
            from wbcore.plugins import capabilities as caps
            bodies.append(json.dumps(caps.call("agent:" + self.aid, "mail.accounts", {}), ensure_ascii=False))
            bodies.append(json.dumps(caps.call("agent:" + self.aid, "data.mail", {}), ensure_ascii=False))
            self.js("POST", "/api/mail/account/delete", {"id": a["id"]})
            oauth._revokers[-1].join(5)
        logs = buf.getvalue()
        for name in ("access.log",):
            pth = os.path.join(store.root(), name)
            if os.path.exists(pth):
                with open(pth) as f:
                    logs += f.read()
        secrets_seen = [CSECRET, code] + list(G["access"]) + list(G["revoked"])
        self.assertTrue(len(secrets_seen) >= 4)
        for s in secrets_seen:
            for b in bodies:
                self.assertNotIn(s, b)
            self.assertNotIn(s, logs)
        self.assertIn("重新登录", logs, "日志里有人话，但没有令牌")


# ============================================================== 浏览器：弹窗登录全流程 + 截图
@unittest.skipIf(T.sync_playwright is None, "没有 playwright")
class OAuthBrowserTest(OAuthBase):
    def test_popup_and_page_flow_and_screenshots(self):
        os.makedirs(T.SHOTS, exist_ok=True)
        b1 = self.gmail_box("boss@gmail.com")
        T.put_mail(b1, T.make_mail("报价确认", ("张三", "zhangsan@example.com"), "7820"))
        a_pw = self.add_gmail("boss@gmail.com", pw="abcdefghijklmnop", name="Gmail 密码")
        self.sync_ok(a_pw["id"])
        self.configure()
        self.gmail_box("expired.user@gmail.com", pw="never-used")
        self.login("expired.user@gmail.com")
        ex = self.acct_by("expired.user@gmail.com")
        store.put_account(dict(ex, name="Gmail 已失效"))
        oauth.forget(ex["id"])
        G["refresh"].pop(store.get_oauth(ex["id"])["refresh_token"], None)
        sync.run_now(ex["id"])
        self.gmail_box("biz.factory@gmail.com", pw="never-used")
        self.login("biz.factory@gmail.com")
        store.put_account(dict(self.acct_by("biz.factory@gmail.com"), name="Gmail 工厂"))
        self.sync_ok(self.acct_by("biz.factory@gmail.com")["id"])
        self.gmail_box("pop.user@gmail.com", pw="never-used")
        self.gmail_box("page.user@gmail.com", pw="never-used")
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        base = "http://127.0.0.1:%d" % self.port
        with T.sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                ctx = br.new_context(viewport=vp, device_scale_factor=1 if name == "desktop" else 2)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(base + "/?mode=mail&view=accounts&_wb_player_frame=1")
                pg.wait_for_selector(".wbm-card", timeout=10000)
                pg.wait_for_timeout(300)
                self.assertGreaterEqual(pg.locator(".wbm-auth.g").count(), 1)
                self.assertEqual(pg.locator(".wbm-auth.bad").count(), 1)
                self.assertGreaterEqual(pg.locator(".wbm-card button[data-act=relogin]").count(), 1)
                pg.screenshot(path=os.path.join(T.SHOTS, "oauth-%s-accounts.png" % name), full_page=True)
                # 设置：回调地址 + 复制 + 指引
                pg.locator("#wbmSetBtn").click()
                pg.wait_for_selector("#wbmStMask.open #wbmGUri", timeout=5000)
                self.assertEqual(pg.locator("#wbmGUri").input_value(), base + "/api/mail/oauth/callback")
                self.assertEqual(pg.locator("#wbmGId").input_value(), CID)
                self.assertEqual(pg.locator("#wbmGSec").input_value(), "")
                self.assertNotIn(CSECRET, pg.content())
                pg.locator(".wbm-gguide summary").click()
                pg.wait_for_timeout(500)
                pg.screenshot(path=os.path.join(T.SHOTS, "oauth-%s-settings.png" % name), full_page=False)
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(500)
                # 添加：Gmail 默认推荐 Google 登录
                pg.locator("#wbmAdd").click()
                pg.wait_for_selector("#wbmAcMask.open #wbmFWay", timeout=5000)
                pg.wait_for_timeout(500)
                self.assertEqual(pg.locator("#wbmFWay button.on").get_attribute("data-way"), "google")
                self.assertTrue(pg.locator("#wbmFPwWrap").is_hidden())
                pg.screenshot(path=os.path.join(T.SHOTS, "oauth-%s-add.png" % name))
                if name == "desktop":
                    # 弹窗流程：弹窗 -> 假 Google -> 回调页 postMessage -> 关窗 -> 主页面刷新账号
                    G["auth_email"] = "pop.user@gmail.com"
                    with pg.expect_popup() as pi:
                        pg.locator("#wbmAcSave").click()
                    pop = pi.value
                    pop.wait_for_event("close", timeout=10000)
                    pg.wait_for_selector(".wbm-card-t span:has-text('pop.user@gmail.com')", timeout=10000)
                    self.assertTrue(pg.locator("#wbmAcMask").get_attribute("aria-hidden") == "true")
                    self.assertIn("已添加 pop.user@gmail.com", pg.locator("#wbmToast").inner_text())
                else:
                    # 弹窗被拦：当前页跳转，回调后跳回账号页并提示
                    pg.locator("#wbmFWay button[data-way=password]").click()
                    self.assertTrue(pg.locator("#wbmFPwWrap").is_visible())
                    pg.locator("#wbmFWay button[data-way=google]").click()
                    pg.evaluate("window.open = function () { return null; }")
                    G["auth_email"] = "page.user@gmail.com"
                    pg.locator("#wbmAcSave").click()
                    # 页面在播放器外壳的 iframe 里时也是整页跳（Google 不让被嵌），回来是外壳 + 里层邮箱页
                    pg.wait_for_url(re.compile(r".*oauth=ok.*"), timeout=10000)
                    fr = pg.frame_locator("iframe.wb-player-frame")
                    fr.locator(".wbm-card-t span:has-text('page.user@gmail.com')").wait_for(timeout=10000)
                    pg.wait_for_timeout(800)
                    self.assertIn("已添加 page.user@gmail.com", fr.locator("#wbmToast").inner_text())
                    inner = [f.url for f in pg.frames if "mode=mail" in f.url and f != pg.main_frame]
                    self.assertTrue(inner and "oauth=" not in inner[0], ("提示后把参数去掉", inner))
                self.assertEqual(errs, [], errs)
                ctx.close()
            # 没设置客户端：添加 Gmail 时默认应用专用密码，Google 那项显示设置指引，「去设置」打开设置弹窗
            oauth.save_client(clear=True)
            ctx = br.new_context(viewport={"width": 1366, "height": 860})
            ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
            pg = ctx.new_page()
            pg.goto(base + "/?mode=mail&view=accounts&_wb_player_frame=1")
            pg.wait_for_selector(".wbm-card", timeout=10000)
            pg.locator("#wbmAdd").click()
            pg.wait_for_selector("#wbmAcMask.open #wbmFWay", timeout=5000)
            self.assertEqual(pg.locator("#wbmFWay button.on").get_attribute("data-way"), "password")
            self.assertTrue(pg.locator("#wbmFPwWrap").is_visible())
            pg.locator("#wbmFWay button[data-way=google]").click()
            self.assertTrue(pg.locator("#wbmAcSave").is_disabled())
            self.assertIn("还没设置", pg.locator("#wbmFG").inner_text())
            pg.wait_for_timeout(400)
            pg.screenshot(path=os.path.join(T.SHOTS, "oauth-desktop-add-unconfigured.png"))
            pg.locator("#wbmFG [data-act=gsetup]").click()
            pg.wait_for_selector("#wbmStMask.open #wbmGId", timeout=5000)
            self.assertEqual(pg.locator("#wbmGState").inner_text(), "未设置")
            ctx.close()
            br.close()
        self.assertEqual(sorted(a["user"] for a in store.accounts() if a.get("auth") == "oauth"),
                         ["biz.factory@gmail.com", "expired.user@gmail.com", "page.user@gmail.com", "pop.user@gmail.com"])


# ============================================================== 配置向导：域名、向导取值、公开页设置、检查配置
HTTPS_HDR = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "wb.example.com"}


class WizardBase(OAuthBase):
    def setUp(self):
        super(WizardBase, self).setUp()
        legal.save_info("", "")
        self.real_fetch = wizard.fetch_page

    def tearDown(self):
        wizard.fetch_page = self.real_fetch
        super(WizardBase, self).tearDown()

    def route_pages_local(self, path_map=None):
        """公网地址 https://wb.example.com 的公开页改从本地测试服务器取（真走 HTTP、不带 cookie）。"""
        local = "http://127.0.0.1:%d" % self.port
        real = self.real_fetch

        def fake(url):
            u = urlparse(url)
            self.assertEqual(u.netloc, "wb.example.com")
            path = (path_map or {}).get(u.path, u.path)
            return real(local + path)
        wizard.fetch_page = fake

    def check(self, headers=None):
        st, r = self.js("POST", "/api/mail/oauth/check", {}, headers=headers)
        self.assertEqual(st, 200, r)
        return {i["id"]: i for i in r["check"]["items"]}, r


class WizardValuesTest(WizardBase):
    def test_registrable_domain(self):
        cases = {"wb.example.org": "example.org", "wb.example.com": "example.com", "mail.a.example.com.cn": "example.com.cn",
                 "x.example.co.uk": "example.co.uk", "foo.github.io": "foo.github.io", "a.b.c.example.org": "example.org",
                 "WB.Example.COM.": "example.com", "example.com:8443": "example.com"}
        for host, want in cases.items():
            self.assertEqual(wizard.registrable_domain(host), (want, ""), host)
        for host in ("192.168.1.9", "10.0.0.2", "::1", "[::1]", "localhost", "nas.local", "router.lan", "server", "co.uk", ""):
            dom, warn = wizard.registrable_domain(host)
            self.assertEqual(dom, "", host)
            self.assertTrue(warn, host)
        self.assertIn("IP", wizard.registrable_domain("192.168.1.9")[1])
        dom, warn = wizard.registrable_domain("ab-cd.trycloudflare.com")
        self.assertEqual(dom, "ab-cd.trycloudflare.com")
        self.assertIn("临时", warn)

    def test_wizard_values_follow_current_address(self):
        st, r = self.js("GET", "/api/mail/accounts", headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "wb.example.org"})
        w = r["google"]["wizard"]
        self.assertEqual(w["home_url"], "https://wb.example.org/about")
        self.assertEqual(w["privacy_url"], "https://wb.example.org/privacy")
        self.assertEqual(w["terms_url"], "https://wb.example.org/terms")
        self.assertEqual(w["redirect_uri"], "https://wb.example.org/api/mail/oauth/callback")
        self.assertEqual(w["domain"], "example.org")
        self.assertTrue(w["public_ok"])
        self.assertEqual(w["public_warn"], "")
        self.assertEqual(w["console"], {"project": "https://console.cloud.google.com/projectcreate",
                                        "branding": "https://console.cloud.google.com/auth/branding",
                                        "audience": "https://console.cloud.google.com/auth/audience",
                                        "client": "https://console.cloud.google.com/auth/clients/create"})
        st, r = self.js("GET", "/api/mail/accounts", headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "mail.shop.com.cn"})
        self.assertEqual(r["google"]["wizard"]["domain"], "shop.com.cn")
        # 局域网 IP / 本机：给警告，网域算不出来
        st, r = self.js("GET", "/api/mail/accounts", headers={"X-Forwarded-Host": "192.168.1.9:8000"})
        w = r["google"]["wizard"]
        self.assertFalse(w["public_ok"])
        self.assertEqual(w["domain"], "")
        self.assertIn("IP", w["domain_warn"])
        self.assertTrue(w["public_warn"])
        st, r = self.js("GET", "/api/mail/accounts")
        w = r["google"]["wizard"]
        self.assertFalse(w["public_ok"])
        self.assertIn("本机", w["public_warn"])
        self.assertEqual(w["home_url"], "http://127.0.0.1:%d/about" % self.port)

    def test_public_info_settings_and_pages(self):
        # 没填：通用文字，不含任何部署者信息
        for p in legal.PATHS:
            html = legal.page(p)
            self.assertIn(legal.DEFAULT_NAME, html)
            self.assertNotIn("mailto:", html)
            for bad in ("example.org", "@gmail.com"):
                self.assertNotIn(bad, html, (p, bad))
            self.assertIn('name="wb-public"', html)
        # 写入（经邮箱设置接口）
        st, r = self.js("POST", "/api/mail/settings", {"public_app_name": "  小王的<工作台>  ", "public_contact": "wang@example.com"})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["google"]["wizard"]["app_name"], "小王的工作台")
        self.assertEqual(r["google"]["wizard"]["contact_email"], "wang@example.com")
        st, hd, raw = self.req("GET", "/privacy", auth=False, xwb=False)
        html = raw.decode()
        self.assertEqual(st, 200)
        self.assertIn("小王的工作台", html)
        self.assertIn('href="mailto:wang@example.com"', html)
        for p in ("/about", "/terms"):
            self.assertIn("wang@example.com", self.req("GET", p, auth=False, xwb=False)[2].decode())
        # 校验：坏邮箱 / 太长 / 类型不对 -> 400，什么都不写（谷歌客户端字段也不写）
        for bad in ({"public_contact": "not-an-email"}, {"public_contact": "a@b"}, {"public_app_name": "x" * 41},
                    {"public_app_name": 5}, {"public_contact": "x@example.com\" onmouseover=\"y", "google_client_id": CID}):
            st, r = self.js("POST", "/api/mail/settings", bad)
            self.assertEqual(st, 400, bad)
        self.assertEqual(legal.info(), {"app_name": "小王的工作台", "contact_email": "wang@example.com"})
        self.assertEqual(oauth.client_id(), "")
        # 引号 / 尖括号在页面里转义
        legal.save_info(app_name="A&B \"quote\" 'x'")
        html = legal.page("/about")
        self.assertIn("A&amp;B &quot;quote&quot; &#x27;x&#x27;", html)
        # 清空 -> 回到通用文字
        st, r = self.js("POST", "/api/mail/settings", {"public_app_name": "", "public_contact": ""})
        self.assertEqual(st, 200)
        self.assertIn(legal.DEFAULT_NAME, legal.page("/privacy"))
        self.assertNotIn("mailto:", legal.page("/privacy"))
        # 文件 0600，归「设置」备份类
        pth = legal._path()
        self.assertEqual(stat.S_IMODE(os.stat(pth).st_mode), 0o600)
        from wbcore import backup
        self.assertIn("data/public_info.json", next(c for c in backup.CATEGORIES if c["id"] == "settings")["paths"])
        # 坏文件当空的
        with open(pth, "w") as f:
            f.write("{bad json")
        self.assertEqual(legal.info(), {"app_name": "", "contact_email": ""})
        self.assertIn(legal.DEFAULT_NAME, legal.page("/terms"))


class WizardCheckTest(WizardBase):
    def test_check_unconfigured_on_local_address(self):
        items, r = self.check()
        self.assertFalse(r["check"]["ok"])
        self.assertEqual(items["address"]["level"], "warn")
        self.assertIn("本机", items["address"]["msg"])
        self.assertEqual(items["pages"]["level"], "warn")
        self.assertIn("跳过", items["pages"]["msg"])
        self.assertEqual(items["client"]["level"], "bad")
        self.assertEqual(items["secret"]["level"], "bad")
        self.assertEqual(items["google"]["level"], "info")
        self.assertEqual(items["login"]["level"], "info")
        self.assertEqual(G["token_calls"], [], "没填 ID / 密钥不联系 Google")
        self.assertIn("要改", r["check"]["summary"])
        for it in items.values():
            self.assertTrue(it["title"] and it["msg"])
        # http 公网 / IP：bad
        items, _ = self.check(headers={"X-Forwarded-Host": "wb.example.com"})
        self.assertEqual(items["address"]["level"], "bad")
        self.assertIn("http", items["address"]["msg"])
        items, _ = self.check(headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "203.0.113.5"})
        self.assertEqual(items["address"]["level"], "bad")
        self.assertIn("IP", items["address"]["msg"])

    def test_check_all_good_then_login(self):
        self.configure()
        self.route_pages_local()
        items, r = self.check(headers=HTTPS_HDR)
        self.assertEqual({k: v["level"] for k, v in items.items()},
                         {"address": "ok", "pages": "ok", "client": "ok", "secret": "ok", "google": "ok", "login": "info"})
        self.assertTrue(r["check"]["ok"])
        self.assertIn("对的", items["google"]["msg"])
        self.assertEqual(G["token_calls"], ["authorization_code"])
        self.assertEqual(r["google"]["wizard"]["domain"], "example.com")
        # 用 Google 登录过、同步成功 -> login ok
        self.gmail_box("boss@gmail.com", pw="never-used")
        self.login("boss@gmail.com")
        self.sync_ok(self.acct_by("boss@gmail.com")["id"])
        items, r = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["login"]["level"], "ok")
        self.assertIn("全部通过", r["check"]["summary"])

    def test_check_login_not_synced_warns(self):
        self.configure()
        self.gmail_box("boss@gmail.com", pw="never-used")
        self.login("boss@gmail.com")
        items, _ = self.check()
        self.assertEqual(items["login"]["level"], "warn")

    def test_check_wrong_secret_and_google_errors(self):
        oauth.save_client(CID, "GOCSPX-WrongSecret-000000")
        self.route_pages_local()
        items, r = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["google"]["level"], "bad")
        self.assertIn("ID 或密钥", items["google"]["msg"])
        self.assertFalse(r["check"]["ok"])
        self.configure()
        G["fail_token"] = (400, {"error": "redirect_uri_mismatch"})
        items, _ = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["google"]["level"], "warn")
        self.assertIn("回调地址", items["google"]["msg"])
        G["fail_token"] = (500, {"error": "backend_error"})
        items, _ = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["google"]["level"], "warn")
        G["fail_token"] = None
        # Google 连不上：警告，不是错误；短超时
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = "http://127.0.0.1:%d/token" % s.getsockname()[1]
        s.close()
        with patch.object(oauth, "TOKEN_URL", dead):
            t0 = time.time()
            items, _ = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["google"]["level"], "warn")
        self.assertIn("连不上 Google", items["google"]["msg"])
        self.assertLess(time.time() - t0, wizard.CHECK_TIMEOUT * 2 + 3)

    def test_check_pages_failures_are_warnings(self):
        self.configure()
        # 公开页被反代挡住要登录（这里用要登录的接口模拟）
        self.route_pages_local({"/about": "/api/mail/accounts", "/privacy": "/privacy"})
        items, r = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["pages"]["level"], "warn")
        self.assertIn("/about", items["pages"]["msg"])
        self.assertTrue(items["pages"]["fix"])
        self.assertTrue(r["check"]["ok"], "公开页失败只算警告")
        # 打开的不是本工作台的页（假 Google 服务器 404 / 别人的页）
        gb = self.gbase

        def other(url):
            return self.real_fetch(gb + urlparse(url).path)
        wizard.fetch_page = other
        items, _ = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["pages"]["level"], "warn")
        # 连不上
        def boom(url):
            raise OSError("connection refused")
        wizard.fetch_page = boom
        items, _ = self.check(headers=HTTPS_HDR)
        self.assertEqual(items["pages"]["level"], "warn")
        self.assertIn("连不上", items["pages"]["msg"])

    def test_fetch_page_real_http_no_cookie_no_redirect(self):
        base = "http://127.0.0.1:%d" % self.port
        self.assertEqual(wizard.check_pages(base)[0], "ok")
        code, mine = wizard.fetch_page(base + "/about")
        self.assertEqual((code, mine), (200, True))
        code, mine = wizard.fetch_page(base + "/api/mail/accounts")    # 不带登录 cookie
        self.assertEqual(code, 401)
        code, mine = wizard.fetch_page(base + "/logout")                # 302：不跟
        self.assertEqual(code, 302)
        self.assertEqual(wizard.check_pages(self.gbase)[0], "warn")

    def test_check_route_security_and_no_secret_leak(self):
        self.assertEqual(self.req("POST", "/api/mail/oauth/check", {}, auth=False)[0], 401)
        self.assertEqual(self.req("POST", "/api/mail/oauth/check", {}, xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/mail/oauth/check", {}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", "/api/mail/oauth/check", {}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.req("POST", "/api/mail/oauth/check", b"{" + b" " * (70 * 1024) + b"}",
                                  headers={"Content-Type": "application/json"})[0], 413)
        self.assertEqual(G["token_calls"], [])
        buf = io.StringIO()
        bodies = []
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.configure()
            self.route_pages_local()
            for creds in ((CID, CSECRET), (CID, "GOCSPX-WrongSecret-000000")):
                oauth.save_client(*creds)
                bodies.append(self.req("POST", "/api/mail/oauth/check", {}, headers=HTTPS_HDR)[2].decode())
            G["fail_token"] = (400, {"error": "weird", "error_description": "echo " + CSECRET})
            oauth.save_client(CID, CSECRET)
            bodies.append(self.req("POST", "/api/mail/oauth/check", {}, headers=HTTPS_HDR)[2].decode())
            bodies.append(self.req("GET", "/api/mail/accounts")[2].decode())
        for b in bodies:
            self.assertNotIn(CSECRET, b)
            self.assertNotIn("WrongSecret", b)
            self.assertNotIn(wizard.CHECK_FAKE_CODE, b)
        self.assertNotIn(CSECRET, buf.getvalue())
        self.assertNotIn("WrongSecret", buf.getvalue())
        self.assertEqual(G["token_calls"].count("authorization_code"), 3)


# ============================================================== 浏览器：配置向导各步 + 检查结果（桌面 / 手机截图）
@unittest.skipIf(T.sync_playwright is None, "没有 playwright")
class WizardBrowserTest(WizardBase):
    OVERFLOW_JS = """(sel) => {
      const root = document.querySelector(sel), out = [];
      if (!root) { return ['no ' + sel]; }
      const r0 = root.getBoundingClientRect();
      if (r0.right > window.innerWidth + 1 || r0.left < -1) { out.push('dialog ' + r0.left + '-' + r0.right); }
      root.querySelectorAll('*').forEach(el => {
        if (el.tagName === 'INPUT' || el.closest('svg') || el.offsetParent === null) { return; }
        const cs = getComputedStyle(el);
        if (cs.overflowX === 'auto' || cs.overflowX === 'scroll') { return; }
        if (el.scrollWidth > el.clientWidth + 2 && cs.textOverflow !== 'ellipsis' && el.clientWidth > 0) {
          out.push(el.tagName + '.' + el.className + ' ' + el.scrollWidth + '>' + el.clientWidth);
        }
        const r = el.getBoundingClientRect();
        if (r.width && (r.right > r0.right + 1 || r.left < r0.left - 1)) { out.push('outside ' + el.tagName + '.' + el.className); }
      });
      return out;
    }"""

    def test_wizard_steps_check_and_screenshots(self):
        os.makedirs(T.SHOTS, exist_ok=True)
        self.route_pages_local()
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        base = "http://127.0.0.1:%d" % self.port
        names = ["1-project", "2-branding", "3-audience", "4-client", "5-fill"]
        with T.sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for dev, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                oauth.save_client(clear=True)
                legal.save_info("", "")
                ctx = br.new_context(viewport=vp, device_scale_factor=1 if dev == "desktop" else 2,
                                     extra_http_headers=HTTPS_HDR, is_mobile=dev == "mobile", has_touch=dev == "mobile")
                ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto(base + "/?mode=mail&view=accounts&_wb_player_frame=1")
                pg.wait_for_selector("#wbmAcctList .wbm-empty.big", timeout=10000)
                pg.evaluate("localStorage.removeItem('wbm_wz_step')")
                # 入口一：添加 Gmail（未配置）-> 打开配置向导
                pg.locator("#wbmAdd").click()
                pg.wait_for_selector("#wbmAcMask.open #wbmFWay", timeout=5000)
                pg.locator("#wbmFWay button[data-way=google]").click()
                pg.locator("#wbmFG [data-act=gwizard]").click()
                pg.wait_for_selector("#wbmWzMask.open #wbmWzBody .wbm-wz-go", timeout=5000)
                pg.wait_for_timeout(600)
                self.assertTrue(pg.locator("#wbmAcMask").get_attribute("aria-hidden") == "true")
                for i, nm in enumerate(names):
                    self.assertIn("%d/5" % (i + 1), pg.locator("#wbmWzTitle").inner_text())
                    go = pg.locator("#wbmWzBody a.wbm-wz-go")
                    if i < 4:
                        href = go.get_attribute("href")
                        self.assertTrue(href.startswith("https://console.cloud.google.com/"), href)
                        self.assertEqual(go.get_attribute("target"), "_blank")
                        self.assertIn("noopener", go.get_attribute("rel"))
                    if i == 1:
                        vals = pg.locator("#wbmWzBody .wbm-copy input").evaluate_all("els => els.map(e => e.value)")
                        for want in ("https://wb.example.com/about", "https://wb.example.com/privacy",
                                     "https://wb.example.com/terms", "example.com"):
                            self.assertIn(want, vals)
                        pg.locator("#wbmWzName").fill("测试工作台")
                        pg.locator("#wbmWzMail").fill("owner@example.com")
                        pg.locator("#wbmWzPubSave").click()
                        pg.wait_for_function("document.getElementById('wbmWzMsg').textContent.indexOf('已保存') >= 0", timeout=5000)
                        self.assertEqual(legal.info(), {"app_name": "测试工作台", "contact_email": "owner@example.com"})
                        vals = pg.locator("#wbmWzBody .wbm-copy input").evaluate_all("els => els.map(e => e.value)")
                        self.assertIn("测试工作台", vals)
                        self.assertIn("owner@example.com", vals)
                        # 一键复制
                        pg.locator("#wbmWzBody .wbm-cp:has-text('应用隐私权政策链接') button[data-copy]").click()
                        pg.wait_for_timeout(200)
                        self.assertEqual(pg.evaluate("navigator.clipboard.readText()"), "https://wb.example.com/privacy")
                        self.assertIn("已复制", pg.locator("#wbmWzBody .wbm-cp:has-text('应用隐私权政策链接') button[data-copy]").inner_text())
                        self.assertIn("徽标", pg.locator("#wbmWzBody").inner_text())
                    if i == 2:
                        txt = pg.locator("#wbmWzBody").inner_text()
                        for want in ("外部", "发布应用", "鼠标停在按钮上", "7 天", "徽标", "example.com"):
                            self.assertIn(want, txt)
                    if i == 3:
                        self.assertEqual(pg.locator("#wbmWzBody .wbm-copy input").input_value(),
                                         "https://wb.example.com/api/mail/oauth/callback")
                        txt = pg.locator("#wbmWzBody").inner_text()
                        for want in ("Web 应用", "JavaScript 来源", "留空", "AI 赋能的智能体", "不用勾"):
                            self.assertIn(want, txt)
                    self.assertEqual(pg.evaluate(self.OVERFLOW_JS, "#wbmWzMask .wbm-wz"), [], (dev, nm))
                    pg.locator("#wbmWzBody").evaluate("e => e.scrollTop = 0")
                    pg.wait_for_timeout(200)
                    pg.screenshot(path=os.path.join(T.SHOTS, "wizard-%s-%s.png" % (dev, nm)))
                    if i in (1, 2, 3) and pg.locator("#wbmWzBody").evaluate("e => e.scrollHeight > e.clientHeight + 4"):
                        pg.locator("#wbmWzBody").evaluate("e => e.scrollTop = e.scrollHeight")   # 长的再截一张滚到底的
                        pg.wait_for_timeout(200)
                        pg.screenshot(path=os.path.join(T.SHOTS, "wizard-%s-%s-bottom.png" % (dev, nm)))
                    if i < 4:
                        pg.locator("#wbmWzNext").click()
                        pg.wait_for_timeout(250)
                # 第⑤步：填 ID / 密钥 -> 保存 -> 自动检查
                self.assertEqual(pg.locator("#wbmWzSec").input_value(), "")
                pg.locator("#wbmWzId").fill(CID)
                pg.locator("#wbmWzSec").fill(CSECRET if dev == "desktop" else "GOCSPX-WrongSecret-000000")
                pg.locator("#wbmWzSave").click()
                pg.wait_for_selector("#wbmWzCk .wbm-ck-l", timeout=20000)
                pg.wait_for_timeout(300)
                self.assertEqual(pg.locator("#wbmWzSec").input_value(), "", "保存后清空密钥输入框")
                self.assertNotIn(CSECRET, pg.content())
                levels = pg.locator("#wbmWzCk .wbm-ck-i").evaluate_all("els => els.map(e => e.className.split(' ').pop())")
                if dev == "desktop":
                    self.assertEqual(levels, ["ok", "ok", "ok", "ok", "ok", "info"])
                    self.assertEqual(pg.locator("#wbmWzAdd").count(), 1)
                else:
                    self.assertEqual(levels[4], "bad")
                    self.assertIn("要改", pg.locator("#wbmWzCk .wbm-ck-sum").inner_text())
                pg.locator("#wbmWzCk").scroll_into_view_if_needed()
                pg.locator("#wbmWzBody").evaluate("e => e.scrollTop = e.scrollHeight")
                pg.wait_for_timeout(200)
                self.assertEqual(pg.evaluate(self.OVERFLOW_JS, "#wbmWzMask .wbm-wz"), [], (dev, "check"))
                pg.screenshot(path=os.path.join(T.SHOTS, "wizard-%s-check.png" % dev))
                # 关掉，入口二：设置 ->「检查配置」直接到第⑤步并检查
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(500)
                pg.locator("#wbmSetBtn").click()
                pg.wait_for_selector("#wbmStMask.open #wbmGCheck", timeout=5000)
                pg.wait_for_timeout(500)
                self.assertEqual(pg.evaluate(self.OVERFLOW_JS, "#wbmStMask .wbm-st"), [], (dev, "settings"))
                pg.screenshot(path=os.path.join(T.SHOTS, "wizard-%s-settings-entry.png" % dev))
                pg.locator("#wbmGCheck").click()
                pg.wait_for_selector("#wbmWzMask.open #wbmWzCk .wbm-ck-l", timeout=20000)
                self.assertIn("5/5", pg.locator("#wbmWzTitle").inner_text())
                if dev == "desktop":
                    pg.locator("#wbmWzAdd").click()
                    pg.wait_for_selector("#wbmAcMask.open #wbmFWay", timeout=5000)
                    self.assertEqual(pg.locator("#wbmFWay button.on").get_attribute("data-way"), "google")
                self.assertEqual(errs, [], errs)
                ctx.close()
            # 用局域网 / 本机 http 地址打开：品牌页顶部给警告，网域算不出
            ctx = br.new_context(viewport={"width": 1366, "height": 860})
            ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
            pg = ctx.new_page()
            pg.goto(base + "/?mode=mail&view=accounts&_wb_player_frame=1")
            pg.wait_for_selector("#wbmAcctList", timeout=10000)
            pg.locator("#wbmSetBtn").click()
            pg.wait_for_selector("#wbmStMask.open #wbmGWizard", timeout=5000)
            pg.wait_for_timeout(400)
            pg.locator("#wbmGWizard").click()
            pg.wait_for_selector("#wbmWzMask.open #wbmWzSteps button[data-step='1']", timeout=5000)
            self.assertIn("5/5", pg.locator("#wbmWzTitle").inner_text(), "已配置：从设置进向导直接到第⑤步")
            pg.locator("#wbmWzSteps button[data-step='1']").click()
            pg.wait_for_timeout(500)
            self.assertIn("本机", pg.locator("#wbmWzBody .wbm-wz-alert").inner_text())
            self.assertEqual(pg.locator("#wbmWzBody .wbm-cp:has-text('已获授权的网域') .wbm-cp-none").count(), 1)
            pg.screenshot(path=os.path.join(T.SHOTS, "wizard-desktop-local-warning.png"))
            ctx.close()
            br.close()


if __name__ == "__main__":
    unittest.main()
