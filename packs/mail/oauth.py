"""「用 Google 登录」（OAuth 2.0 授权码 + PKCE，客户端由部署者自带）：Gmail 账号用 IMAP XOAUTH2 收信。

通用版不内置任何 client id / secret：部署者在「邮箱 → 设置」里填自己 Google Cloud 项目的
「Web 应用」类型 OAuth 客户端。client id 存 accounts.json 的设置里（不是机密），client secret 存
secrets.json 的 "_google" 项（0600，接口只回「已设置」，备份归密钥类）。

流程：
  POST /api/mail/oauth/start           -> 生成 state（随机 32 字节，一次性，10 分钟过期，绑定当前工作台登录会话）
                                          + PKCE（S256），返回 Google 授权地址；页面开弹窗（被拦截就当前页跳）
  GET  /api/mail/oauth/callback        -> 核对 state（会话也要对得上），带 code_verifier 换令牌，从 id_token
                                          （直接从 token 端点经 TLS 拿到，按 OIDC 规范可不验签）或 userinfo 取邮箱，
                                          新建 / 更新同一邮箱的 Gmail 账号，返回一个小页面：postMessage 给 opener
                                          （目标 origin = 自己的 origin）+ BroadcastChannel，然后关窗；当前页跳转模式就跳回账号页。
工作台登录 cookie 是 SameSite=Lax（wbcore/handler.sess_cookie），从 Google 跳回来的顶层 GET 会带上，
所以回调照常要求登录，并且 state 必须是同一个会话发起的（只凭 state 不够）。

令牌：每个账号一个 refresh token（secrets.json 里 {账号 id: {"oauth": {"refresh_token", "scope"}, "at"}}）；
access token 只在内存，过期前 REFRESH_EARLY 秒用 refresh token 换新的。invalid_grant / 401 -> SourceError("reauth")：
账号标「需要重新登录」、暂停自动同步，不反复重试；网络错误 -> SourceError("network")，按同步的退避走。
删除账号时后台调 revoke（失败不影响删除）。

绝不打印、记录、回传 client secret / access token / refresh token / 授权码。
"""
import base64
import hashlib
import json
import re
import secrets as _secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from packs.mail import store
from packs.mail.sources import SourceError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
SCOPE = "https://mail.google.com/ openid email"
MAIL_SCOPE = "https://mail.google.com/"
CALLBACK_PATH = "/api/mail/oauth/callback"
STATE_TTL = 600
STATE_MAX = 50
TIMEOUT = 20
RESP_MAX = 256 * 1024
REFRESH_EARLY = 120
CLIENT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,180}\.apps\.googleusercontent\.com\Z")
CLIENT_SECRET_RE = re.compile(r"[\x21-\x7e]{8,200}\Z")
HOST_RE = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                     r"(?::\d{1,5})?\Z")
SECRET_KEY = "_google"

_lock = threading.Lock()
_states = {}        # state -> {"sess", "verifier", "redirect", "exp", "mode", "account"}
_tokens = {}        # 账号 id -> (access_token, 过期时间)：只在内存
_acct_locks = {}
_revokers = []      # 测试用：最近的吊销线程


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect blocked", headers, fp)


# 认环境变量里的代理（国内部署连 Google 可能要走代理），不跟重定向
_opener = urllib.request.build_opener(_NoRedirect)


# ---------------------------------------------------------------- 客户端配置
def client_id():
    return str(store.settings().get("google_client_id") or "")


def client_secret():
    v = store.raw_secret(SECRET_KEY)
    return str(v.get("client_secret") or "") if isinstance(v, dict) else ""


def configured():
    return bool(client_id() and client_secret())


def save_client(cid=None, secret=None, clear=False):
    """cid=None 不改；secret 空 / None = 不改；clear=True 两个都删。不合格 raise ValueError（人话）。"""
    if clear:
        store.save_settings({"google_client_id": ""})
        store.put_raw_secret(SECRET_KEY, None)
        return
    if cid is not None:
        cid = str(cid).strip()
        if cid and not CLIENT_ID_RE.match(cid):
            raise ValueError("客户端 ID 格式不对：应该形如 1234567890-abc123.apps.googleusercontent.com")
    if secret:
        secret = str(secret).strip()
        if not CLIENT_SECRET_RE.match(secret):
            raise ValueError("客户端密钥格式不对（从 Google Cloud 复制，形如 GOCSPX-…，不要带空格）")
    if cid is not None:
        store.save_settings({"google_client_id": cid})
    if secret:
        store.put_raw_secret(SECRET_KEY, {"client_secret": secret})


def public_config(h=None):
    base = external_base(h) if h is not None else ""
    redirect = (base + CALLBACK_PATH) if base else ""
    warn = ""
    if redirect and not redirect.startswith("https://"):
        host = urllib.parse.urlsplit(redirect).hostname or ""
        if host not in ("localhost", "127.0.0.1"):
            warn = "当前地址不是 https，Google 不接受这个回调地址：请用 https 外网地址（如 cloudflared 的域名）打开工作台再设置和登录"
    return {"client_id": client_id(), "has_secret": bool(client_secret()), "configured": configured(),
            "redirect_uri": redirect, "warn": warn}


# ---------------------------------------------------------------- 回调地址（按当前请求的外部地址推导）
def _first(v):
    return str(v or "").split(",")[0].strip()


def external_base(h):
    """反代 / cloudflared 后面：认 X-Forwarded-Proto / X-Forwarded-Host（逗号分隔取第一个）、CF-Visitor；
    否则用 Host + http。主机名不合法返回 ""。"""
    proto = _first(h.headers.get("X-Forwarded-Proto")).lower()
    if proto not in ("http", "https"):
        proto = "https" if "https" in str(h.headers.get("CF-Visitor") or "") else "http"
    host = _first(h.headers.get("X-Forwarded-Host")) or _first(h.headers.get("Host"))
    if not host or len(host) > 260 or not HOST_RE.match(host):
        return ""
    host = host.lower()
    if (proto == "https" and host.endswith(":443")) or (proto == "http" and host.endswith(":80")):
        host = host.rsplit(":", 1)[0]
    return "%s://%s" % (proto, host)


def redirect_uri(h):
    base = external_base(h)
    return (base + CALLBACK_PATH) if base else ""


# ---------------------------------------------------------------- state + PKCE
def _sess_hash(tok):
    return hashlib.sha256(("wbm-oauth|" + str(tok or "")).encode("utf-8")).hexdigest()


def _b64url(b):
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def pkce_challenge(verifier):
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def begin(sess_token, redirect, mode="popup", account="", login_hint=""):
    """生成 state 和 PKCE，返回 Google 授权地址。"""
    if not configured():
        raise ValueError("还没设置 Google OAuth 客户端：先在「设置」里填客户端 ID 和客户端密钥")
    if not redirect:
        raise ValueError("推不出工作台的外部地址（Host 头不对），没法生成回调地址")
    state = _b64url(_secrets.token_bytes(32))
    verifier = _b64url(_secrets.token_bytes(48))     # 64 个字符，RFC 7636 要 43–128
    now = time.time()
    with _lock:
        for k in [k for k, v in _states.items() if v["exp"] < now]:
            _states.pop(k, None)
        if len(_states) >= STATE_MAX:   # 防止被刷爆：丢最旧的
            for k in sorted(_states, key=lambda k: _states[k]["exp"])[:len(_states) - STATE_MAX + 1]:
                _states.pop(k, None)
        _states[state] = {"sess": _sess_hash(sess_token), "verifier": verifier, "redirect": redirect,
                          "exp": now + STATE_TTL, "mode": "page" if mode == "page" else "popup", "account": account}
    params = [("response_type", "code"), ("client_id", client_id()), ("redirect_uri", redirect), ("scope", SCOPE),
              ("access_type", "offline"), ("prompt", "consent select_account"), ("state", state),
              ("code_challenge", pkce_challenge(verifier)), ("code_challenge_method", "S256"),
              ("include_granted_scopes", "true")]
    if login_hint:
        params.append(("login_hint", login_hint))
    return AUTH_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def take_state(state, sess_token):
    """一次性取走 state：不存在 / 过期 / 会话不对都返回 (None, 人话)。不管对不对，取过就作废。"""
    if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", state):
        return None, "登录请求无效（state 不对），请回到邮箱页重新点「用 Google 登录」"
    with _lock:
        st = _states.pop(state, None)
    if not st:
        return None, "这个登录请求已经用过或不存在了，请回到邮箱页重新点「用 Google 登录」"
    if st["exp"] < time.time():
        return None, "登录请求超过 10 分钟已过期，请重新点「用 Google 登录」"
    if not _secrets.compare_digest(st["sess"], _sess_hash(sess_token)):
        return None, "工作台登录状态变了（不是发起登录的那个会话），请回到邮箱页重新点「用 Google 登录」"
    return st, ""


def state_mode(state):
    """回调页出错时要知道是弹窗还是当前页（不取走）。"""
    with _lock:
        st = _states.get(state) if isinstance(state, str) else None
    return (st or {}).get("mode") or "popup"


# ---------------------------------------------------------------- HTTP（只认本模块常量里的 Google 地址）
def _post_form(url, fields, timeout=None):
    data = urllib.parse.urlencode(fields).encode("ascii")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    return _do(req, timeout)


def _do(req, timeout=None):
    """返回 (状态码, dict)。网络错误 raise SourceError("network"/"timeout")；消息里不带请求内容。"""
    try:
        with _opener.open(req, timeout=timeout or TIMEOUT) as r:
            raw = r.read(RESP_MAX + 1)
            code = r.status
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(RESP_MAX + 1)
        except Exception:
            raw = b""
        code = e.code
    except (socket.timeout, TimeoutError):
        raise SourceError("timeout", "连接 Google 超时")
    except urllib.error.URLError as e:
        reason = getattr(e, "reason", "")
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise SourceError("timeout", "连接 Google 超时")
        raise SourceError("network", "连不上 Google（%s）：服务器要能访问 oauth2.googleapis.com" % str(reason)[:60])
    except OSError as e:
        raise SourceError("network", "连不上 Google（%s）" % (getattr(e, "strerror", "") or str(e))[:60])
    if len(raw) > RESP_MAX:
        raise SourceError("protocol", "Google 返回的内容太大")
    try:
        d = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        d = {}
    return code, d if isinstance(d, dict) else {}


def _err_text(d):
    e = str(d.get("error") or "")[:40]
    desc = re.sub(r"\s+", " ", str(d.get("error_description") or ""))[:120]
    return e, desc


def exchange_code(code, verifier, redirect):
    """授权码 -> 令牌字典（access_token、refresh_token、expires_in、id_token、scope）。出错 raise ValueError（人话）。"""
    try:
        st, d = _post_form(TOKEN_URL, {"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                                       "redirect_uri": redirect, "client_id": client_id(),
                                       "client_secret": client_secret()})
    except SourceError as e:
        raise ValueError(e.msg)
    if st != 200 or not d.get("access_token"):
        e, desc = _err_text(d)
        if e == "invalid_client":
            raise ValueError("Google 不认这个客户端：检查「设置」里的客户端 ID 和客户端密钥是否是同一个客户端的")
        if e == "redirect_uri_mismatch":
            raise ValueError("回调地址和 Google Cloud 里登记的不一致：把设置里显示的回调地址原样加到「已获授权的重定向 URI」")
        if e == "invalid_grant":
            raise ValueError("授权码无效或已过期，请重新点「用 Google 登录」")
        raise ValueError("换取令牌失败（%s%s）" % (e or "HTTP %d" % st, "：" + desc if desc else ""))
    return d


def _id_token_claims(tok):
    """id_token 直接从 token 端点（TLS）拿到，按 OIDC Core 3.1.3.7 可以不验签；只取 email / email_verified / aud。"""
    try:
        part = str(tok).split(".")[1]
        part += "=" * (-len(part) % 4)
        d = json.loads(base64.urlsafe_b64decode(part.encode("ascii")).decode("utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def email_of(tokens):
    """从 id_token 或 userinfo 取邮箱地址（要已验证）。拿不到 raise ValueError。"""
    c = _id_token_claims(tokens.get("id_token") or "")
    email, verified = c.get("email"), c.get("email_verified")
    aud = c.get("aud")
    if email and aud and aud != client_id() and not (isinstance(aud, list) and client_id() in aud):
        email = None   # 不是发给我们这个客户端的 id_token：不认
    if not email:
        req = urllib.request.Request(USERINFO_URL, headers={"Authorization": "Bearer " + tokens["access_token"],
                                                            "Accept": "application/json"})
        try:
            st, d = _do(req)
        except SourceError as e:
            raise ValueError("取 Google 账号邮箱失败：" + e.msg)
        if st != 200:
            raise ValueError("取 Google 账号邮箱失败（HTTP %d）" % st)
        email, verified = d.get("email"), d.get("email_verified")
    email = str(email or "").strip().lower()
    if not re.fullmatch(r"[^\s@]{1,128}@[^\s@]{1,253}", email):
        raise ValueError("Google 没有返回邮箱地址（授权时要允许「查看你的电子邮件地址」）")
    if verified is False or str(verified).lower() == "false":
        raise ValueError("这个 Google 账号的邮箱还没验证，不能用")
    return email


def has_mail_scope(tokens):
    sc = tokens.get("scope")
    if sc is None:
        return True    # 没回 scope 字段：当作给了（真不行 IMAP 会说）
    return MAIL_SCOPE in str(sc).split()


# ---------------------------------------------------------------- 账号令牌
def _alock(aid):
    with _lock:
        return _acct_locks.setdefault(aid, threading.Lock())


def save_tokens(aid, tokens):
    """回调换到的令牌：refresh token 存密钥文件，access token 只放内存。"""
    rt = tokens.get("refresh_token") or ""
    if rt:
        store.set_oauth(aid, {"refresh_token": rt, "scope": str(tokens.get("scope") or "")[:300]})
    exp = time.time() + max(60, int(tokens.get("expires_in") or 3600))
    with _lock:
        _tokens[aid] = (tokens["access_token"], exp)


def forget(aid):
    with _lock:
        _tokens.pop(aid, None)


def access_token(aid, force=False):
    """给 IMAP 用的 access token：内存里没有或快过期就用 refresh token 换。
    invalid_grant / 401 -> SourceError("reauth")；网络 -> SourceError("network"/"timeout")；客户端配错 -> SourceError("auth")。"""
    with _alock(aid):
        with _lock:
            hit = _tokens.get(aid)
        if hit and not force and hit[1] - REFRESH_EARLY > time.time():
            return hit[0]
        o = store.get_oauth(aid)
        rt = (o or {}).get("refresh_token") or ""
        if not rt:
            raise SourceError("reauth", "还没用 Google 登录（或令牌已删除），请点「重新登录」")
        if not configured():
            raise SourceError("config", "Google OAuth 客户端没设置（或被清掉了）：到邮箱「设置」里填客户端 ID 和密钥")
        st, d = _post_form(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": rt, "client_id": client_id(),
                                       "client_secret": client_secret()})
        if st == 200 and d.get("access_token"):
            if d.get("refresh_token") and d["refresh_token"] != rt:   # 轮换了就存新的
                store.set_oauth(aid, {"refresh_token": d["refresh_token"], "scope": str(d.get("scope") or o.get("scope") or "")[:300]})
            exp = time.time() + max(60, int(d.get("expires_in") or 3600))
            with _lock:
                _tokens[aid] = (d["access_token"], exp)
            return d["access_token"]
        e, desc = _err_text(d)
        with _lock:
            _tokens.pop(aid, None)
        if e == "invalid_grant" or (st == 401 and e != "invalid_client"):
            raise SourceError("reauth", "Google 登录已失效，请点「重新登录」")
        if e in ("invalid_client", "unauthorized_client"):
            raise SourceError("auth", "Google 不认这个 OAuth 客户端：检查邮箱「设置」里的客户端 ID 和密钥")
        if st >= 500 or st == 429:
            raise SourceError("network", "Google 暂时不可用（HTTP %d），稍后自动重试" % st)
        raise SourceError("protocol", "刷新 Google 令牌失败（%s）" % (e or "HTTP %d" % st))


def revoke_async(refresh_token):
    """删账号时吊销 refresh token：后台线程，失败只打一行日志（不带令牌）。"""
    if not refresh_token:
        return None

    def run():
        try:
            st, _ = _post_form(REVOKE_URL, {"token": refresh_token})
            if st != 200:
                print("[mail] 吊销 Google 令牌没成功（HTTP %d），可在 myaccount.google.com/permissions 手动移除" % st, flush=True)
        except SourceError as e:
            print("[mail] 吊销 Google 令牌没成功：%s" % e.msg, flush=True)
        except Exception as e:
            print("[mail] 吊销 Google 令牌出错：%s" % type(e).__name__, flush=True)
    t = threading.Thread(target=run, daemon=True, name="mail-oauth-revoke")
    t.start()
    _revokers[:] = _revokers[-4:] + [t]
    return t


def xoauth2(user, token):
    return "user=%s\x01auth=Bearer %s\x01\x01" % (user, token)
