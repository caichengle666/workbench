"""cloud-mail（maillab/cloud-mail，部署在 Cloudflare Workers，没有 IMAP）适配器，走它的开放 API：

  POST {base}/api/login {email, password}            -> data.token
  之后请求头 Authorization: <token>（不加 Bearer）
  GET  {base}/api/account/list?size=30                -> data[]：accountId / email（这个用户名下的邮箱地址）
  GET  {base}/api/email/list?accountId=&type=0&emailId=<游标>&size=50&timeSort=0&full=1
                                                      -> data.list[]：emailId、sendEmail、name、subject、toEmail、
                                                         unread（0 未读）、content（HTML）、text、createTime（UTC）、attList
  GET  {base}/api/my/loginUserInfo                    -> 测试连接时看是不是管理员账号
  「显示该服务下所有地址的邮件」（2026-12-03，账号字段 cm_all；没有这个字段的旧账号：cm_address 空 = 开）——照 maillab/cloud-mail
  源码（mail-worker/src/api/all-email-api.js、service/email-service.js 的 allList / list、security/security.js）：
  GET  {base}/api/allEmail/list?type=receive&emailId=<游标>&size=50&timeSort=0&full=1
                                                      -> 整个服务所有收件（含别的用户名下的地址、没人认领的地址
                                                         accountId=0），要 all-email:query 权限或管理员；没权限是 JSON
                                                         code 403「权限不足」（HTTP 200），老版本没有这个路由是 HTTP 404
  GET  {base}/api/email/list?...&allReceive=1         -> 登录用户自己名下所有地址的收件（普通用户就有）
  所以：开了 = 先走 allEmail（mode "all"）；403 / 404 降级成 allReceive=1（mode "user"，只有登录用户名下的地址）并给中文提示；
  关了 = 原来的只收一个地址（mode "one"，显式 allReceive=0）。三种模式的 emailId 是同一张表的主键，切换时不用换 key：
  变宽（one → user → all）不清缓存、按首次回填补拉；变窄清掉缓存重拉（别的地址的信不该留着）。
  发信只能用登录用户自己名下的地址（email-service.send 查 accountRow.userId === userId），所以回信 / 转发的「原收件地址」
  不在名下时用账号地址发（草稿的 send_from，见 send()）。
  POST {base}/api/email/send {accountId, receiveEmail[], ccEmail[], bccEmail[], subject, text, content, attachments[],
                              sendType: "reply"|"", emailId}   -> 发信（2026-12-02，只由用户确认发送调用；cloud-mail 自己
                                                      存进「已发送」，回复时它按 emailId 找原信的 Message-ID 填 In-Reply-To）。
                                                      业务错误（发件功能关了、角色禁止发件、额度满、没配发信服务）是
                                                      JSON code 403 / 500 + message，原样转成中文提示，不当成令牌过期重登。
  删除（2026-12-03，照 maillab/cloud-mail 源码 mail-worker/src/api/email-api.js、all-email-api.js、service/email-service.js、
  security/security.js 查过）：
  DELETE {base}/api/email/delete?emailIds=<id,…>     -> 要「邮件删除」权限（email:delete），只动登录用户自己名下的信
                                                      （where userId = 登录用户；别人的 / 没人认领的悄悄不动）。站点设置
                                                      syncDelete 开着 = 物理删除；关着（默认）= 标 isDel=1（软删除），但 cloud-mail
                                                      **没有按封恢复的接口**（只有管理员恢复整个用户时 restoreByUserId 连带恢复）
  DELETE {base}/api/allEmail/delete?emailIds=<id,…>  -> 管理员（all-email:delete）物理删除任何一封
  所以对工作台来说 cloud-mail 的删除一律当作**永久删除、撤销不了**：页面先弹确认，Agent 调 mail.trash 删 cloud-mail 的信每次问
  （ask_if = delete）。收件地址在登录用户名下的走 email/delete，不在名下的（「所有地址」模式下别人的、没人认领的）走
  allEmail/delete（没权限 = JSON code 403，原样转中文提示，不重登）。
  附件：attList 项带 key 时 GET {base}/oss/<key>（带 Authorization），拿不到就提示去 cloud-mail 网页下载。
  发信带附件（2026-12-02 第二版，照 maillab/cloud-mail 源码：mail-vue/src/layout/write/index.vue 的 chooseFile 发
  {content: 纯 base64（不带 data: 前缀）, filename, size, contentType}，mail-worker/src/service/email-service.js 的 send
  最多 10 个附件（attLimit），Resend 用 contentType、Cloudflare Email 用 mimeType / contentType / type，
  att-service.js 的 saveSendAtt 存「已发送」时 base64ToUint8Array(content) + 用 type 当 mimeType）：
  所以每个附件给 {filename, content, size, contentType, mimeType, type}，多于 10 个在本地就报错。

- 令牌只放内存（不落盘），过期 / 401 自动重新登录一次再试；第二次还不行算认证失败。
- 快速轮询（2026-12-05，账号可设 15 / 30 / 60 秒）：后台定时同步（ctx.quick）尽量每次只发 1 个请求——令牌本来就缓存在内存；
  地址列表（/api/account/list）缓存 ADDR_TTL 秒；「全部邮件」被拒降级成 user 之后 ALL_RETRY 秒内不再先试 allEmail。
  用户点「立即同步」/ 测试（ctx.quick=False）一律不用缓存，照原来的顺序重新查。
- 增量接口（2026-12-08，Cloudflare 免费版每次 CPU 上限 10 毫秒，原来每 15 秒拉 50 封全文、中位 35 毫秒，约 1.4% 被掐成 503）：
  快速轮询且已回填完成时改调 cloud-mail 自带的「最新邮件」接口，只拿比 max_id 新的信，没新信时几乎不花 CPU——
  GET {base}/api/email/latest?emailId=<max_id>&accountId=&allReceive=0|1   （one / user 模式）
  GET {base}/api/allEmail/latest?emailId=<max_id>                         （all 模式）
  -> data[]：emailId > max_id 的收件，按新到旧，最多 50 封，全字段（照 maillab/cloud-mail email-service.js latest /
  allEmailLatest）。返回满 50 封（可能还有更多）、模式要变、到点该再试 allEmail、接口 404（老版本，NOLATEST_RETRY 秒内不再试）
  或 403 时退回原来的翻页。已读状态：增量接口只带新信，所以每 UNREAD_TTL 秒另取一页摘要（full=0，不带正文）同步已读 / 未读。
  用户点「立即同步」照旧走完整翻页。
- 增量：记下见过的最大 emailId，按「新的在前」翻页直到碰到它；首次只回填 days 天 / max_msgs 封。
- 只认 https（本机 127.0.0.1 / localhost 例外，给自测用）；不跟重定向；单个响应最大 16MB。
"""
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from packs.mail import mime
from packs.mail.sources import Source, SourceError, SyncResult

TIMEOUT = 20
RESP_MAX = 16 * 1024 * 1024
ATT_MAX = 30 * 1024 * 1024
PAGE = 50
PAGES_MAX = 40
_tokens = {}                 # 账号 id -> (令牌, base, email, 密码指纹)：只在内存
_tok_lock = threading.Lock()
ADDR_TTL = 600               # 快速轮询时地址列表缓存多久（秒）
ALL_RETRY = 1800             # 快速轮询时「全部邮件」没权限 / 没有这个接口的结论保留多久（秒）再重试
_addrs = {}                  # 账号 id -> (时间, base, email, 密码指纹, rows)：只在内存
UNREAD_TTL = 600             # 走增量接口时，多久另取一页摘要同步已读状态（秒）
NOLATEST_RETRY = 86400       # 增量接口 404（老版本 cloud-mail）后多久再试（秒）


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect blocked", headers, fp)


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


class _Expired(Exception):
    pass


MODES = ("one", "user", "all")    # 只收一个地址 / 登录用户名下所有地址 / 整个服务所有地址（管理员）
_RANK = {"one": 0, "user": 1, "all": 2}


def want_all(cfg):
    """账号要不要显示整个服务下所有地址的邮件。cm_all 没设过（旧账号）：没指定收取地址 = 开。"""
    v = (cfg or {}).get("cm_all")
    if isinstance(v, bool):
        return v
    return not str((cfg or {}).get("cm_address") or "").strip()


def bare_addr(v):
    """「名字 <a@b.c>」/ 「a@b.c」-> a@b.c（小写）；不像邮箱地址返回 ""。"""
    v = str(v or "").strip()
    m = re.search(r"<([^<>\s]{1,254})>", v)
    if m:
        v = m.group(1)
    v = v.strip().lower()
    return v if re.fullmatch(r"[^\s@<>\"',;]{1,128}@[^\s@<>\"',;]{1,253}", v) else ""


def norm_base(u):
    """cloud-mail 地址：https://mail.example.com（可带子路径），去掉结尾的 / 和 /api。不合法返回 ""。"""
    u = str(u or "").strip().rstrip("/")
    if u.endswith("/api"):
        u = u[:-4]
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        return ""
    if p.scheme not in ("https", "http") or not p.hostname or p.username or p.password or p.query or p.fragment:
        return ""
    if re.search(r"[\s\\<>\"']", u) or len(u) > 300:
        return ""
    if p.scheme == "http" and p.hostname not in ("127.0.0.1", "localhost", "::1"):
        return ""
    return u


def _fp(secret):
    import hashlib
    return hashlib.sha256(("wb-mail|" + secret).encode("utf-8")).hexdigest()[:16]


def forget_token(aid):
    with _tok_lock:
        _tokens.pop(aid, None)
        _addrs.pop(aid, None)


def _cm_time(s):
    """cloud-mail 的 createTime 是 UTC「YYYY-MM-DD HH:MM:SS」。"""
    try:
        import calendar
        t = time.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S")
        return int(calendar.timegm(t))
    except (ValueError, TypeError):
        return int(time.time())


class CloudMailSource(Source):
    kind = "cloudmail"
    supports_mark_read = False

    def __init__(self, cfg, secret):
        Source.__init__(self, cfg, secret)
        self.aid = cfg.get("id") or "-"
        self.base = norm_base(cfg.get("base"))
        self.email = str(cfg.get("user") or cfg.get("email") or "").strip()
        self.address = str(cfg.get("cm_address") or "").strip().lower()

    # ---------------------------------------------------------------- HTTP
    def _check(self):
        if not self.base:
            raise SourceError("config", "cloud-mail 地址不对：要 https:// 开头，例如 https://mail.example.com")
        if not self.email or "@" not in self.email:
            raise SourceError("config", "还没填 cloud-mail 登录邮箱")
        if not self.secret:
            raise SourceError("config", "还没填 cloud-mail 密码")

    def _http(self, method, path, params=None, body=None, token=None, raw=False, limit=RESP_MAX, expire=(401, 403)):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode([(k, v) for k, v in params.items() if v is not None])
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json" if not raw else "*/*")
        req.add_header("User-Agent", "workbench-mail/1.0")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", token)
        try:
            resp = _opener.open(req, timeout=TIMEOUT)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise _Expired()
            if e.code in (301, 302, 303, 307, 308):
                raise SourceError("config", "cloud-mail 地址发生了跳转（%d），请填跳转后的最终地址" % e.code)
            if e.code == 404:
                err = SourceError("config", "这个地址上没有 cloud-mail 接口（404），检查地址是否正确")
                err.cm_code = 404
                raise err
            if e.code == 429:
                raise SourceError("network", "cloud-mail 请求太频繁（429），稍后再试")
            raise SourceError("protocol", "cloud-mail 返回 HTTP %d" % e.code)
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "连接 cloud-mail 超时")
        except urllib.error.URLError as e:
            r = getattr(e, "reason", e)
            if isinstance(r, (socket.timeout, TimeoutError)):
                raise SourceError("timeout", "连接 cloud-mail 超时")
            raise SourceError("network", "连不上 cloud-mail（%s）" % str(r)[:80])
        except OSError as e:
            raise SourceError("network", "连不上 cloud-mail（%s）" % str(e)[:80])
        try:
            blob = resp.read(limit + 1)
            ctype = resp.headers.get("Content-Type", "")
        finally:
            resp.close()
        if len(blob) > limit:
            raise SourceError("too_large", "cloud-mail 返回的内容太大")
        if raw:
            return blob, ctype
        try:
            j = json.loads(blob.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise SourceError("protocol", "cloud-mail 返回的不是 JSON（地址是不是填成了网页地址以外的东西？）")
        if not isinstance(j, dict):
            raise SourceError("protocol", "cloud-mail 返回格式不对")
        code = j.get("code")
        if code in expire and token:
            raise _Expired()
        if code != 200:
            msg = str(j.get("message") or j.get("msg") or "")[:120]
            if path == "/api/login":
                raise SourceError("auth", "cloud-mail 登录失败：%s" % (msg or "邮箱或密码不对"))
            err = SourceError("protocol", "cloud-mail 返回错误：%s" % (msg or code))
            err.cm_code = code
            raise err
        return j.get("data")

    def _login(self):
        self._check()
        try:
            data = self._http("POST", "/api/login", body={"email": self.email, "password": self.secret})
        except _Expired:
            raise SourceError("auth", "cloud-mail 登录失败：邮箱或密码不对（401）")
        tok = (data or {}).get("token") if isinstance(data, dict) else None
        if not isinstance(tok, str) or not tok or len(tok) > 8192:
            raise SourceError("auth", "cloud-mail 登录没有返回令牌")
        with _tok_lock:
            _tokens[self.aid] = (tok, self.base, self.email, _fp(self.secret))
        return tok

    def _token(self):
        with _tok_lock:
            t = _tokens.get(self.aid)
        if t and t[1] == self.base and t[2] == self.email and t[3] == _fp(self.secret):
            return t[0]
        return self._login()

    def api(self, method, path, params=None, body=None, raw=False, limit=RESP_MAX, expire=(401, 403)):
        """带令牌调；401 / 令牌过期自动重新登录一次再试。"""
        self._check()
        tok = self._token()
        try:
            return self._http(method, path, params, body, token=tok, raw=raw, limit=limit, expire=expire)
        except _Expired:
            forget_token(self.aid)
        tok = self._login()
        try:
            return self._http(method, path, params, body, token=tok, raw=raw, limit=limit, expire=expire)
        except _Expired:
            forget_token(self.aid)
            raise SourceError("auth", "cloud-mail 拒绝访问（重新登录后仍是 401），检查账号是否被禁用")

    # ---------------------------------------------------------------- 统一接口
    def _addresses(self):
        rows = self.api("GET", "/api/account/list", {"size": 30})
        if isinstance(rows, dict):
            rows = rows.get("list") or []
        return [r for r in (rows or []) if isinstance(r, dict) and r.get("accountId") is not None and not r.get("isDel")]

    def _addresses_cached(self, quick):
        """快速轮询用：ADDR_TTL 内用上次的地址列表（同一个 base / 登录邮箱 / 密码）；否则重新查并记下。"""
        key = (self.base, self.email, _fp(self.secret))
        if quick:
            with _tok_lock:
                c = _addrs.get(self.aid)
            if c and c[1:4] == key and time.time() - c[0] < ADDR_TTL:
                return [dict(r) for r in c[4]]
        rows = self._addresses()
        with _tok_lock:
            _addrs[self.aid] = (time.time(),) + key + ([dict(r) for r in rows],)
        return rows

    def _pick(self, rows):
        want = self.address or self.email.lower()
        for r in rows:
            if str(r.get("email") or "").lower() == want:
                return r
        if self.address:
            raise SourceError("config", "cloud-mail 账号下没有邮箱地址 %s" % self.address)
        return rows[0] if rows else None

    def _no_all(self, e):
        """allEmail 被拒（没权限 403 / 老版本没这个路由 404）返回降级提示；别的错误返回 None（照常抛）。"""
        code = getattr(e, "cm_code", None)
        if code == 403:
            return ("这个 cloud-mail 账号没有「全部邮件」权限（不是管理员），只能显示它自己名下的地址。"
                    "要看服务下所有地址，请改用管理员账号登录，或在 cloud-mail「角色」里给它加「全部邮件 · 查看」权限")
        if code == 404:
            return "这个 cloud-mail 版本没有「全部邮件」接口，只能显示登录用户自己名下的地址；升级 cloud-mail 后会自动显示全部"
        return None

    def _page(self, mode, cm_aid, cursor, full=1):
        if mode == "all":
            params = {"type": "receive", "size": PAGE, "timeSort": 0, "full": full}
            path = "/api/allEmail/list"
        else:
            params = {"accountId": cm_aid, "type": 0, "size": PAGE, "timeSort": 0, "full": full,
                      "allReceive": 1 if mode == "user" else 0}
            path = "/api/email/list"
        if cursor is not None:
            params["emailId"] = cursor
        # allEmail 只认 401 为令牌过期：它的 JSON code 403 是「权限不足」，要降级而不是反复重新登录；email/list 照旧
        data = self.api("GET", path, params, expire=(401,) if mode == "all" else (401, 403)) or {}
        items = data.get("list") if isinstance(data, dict) else None
        return [x for x in (items or []) if isinstance(x, dict) and str(x.get("emailId", "")).isdigit()]

    def _latest(self, mode, cm_aid, last):
        """增量接口：只取 emailId > last 的收件（新到旧，最多 50 封）。"""
        if mode == "all":
            data = self.api("GET", "/api/allEmail/latest", {"emailId": last}, expire=(401,))
        else:
            data = self.api("GET", "/api/email/latest", {"emailId": last, "accountId": cm_aid,
                                                        "allReceive": 1 if mode == "user" else 0})
        if isinstance(data, dict):
            data = data.get("list")
        return [x for x in (data or []) if isinstance(x, dict) and str(x.get("emailId", "")).isdigit()]

    def _quick_latest(self, state, want, cm_aid, ctx):
        """快速轮询走增量接口。返回 (SyncResult 或 None, 要并进完整同步状态的字段)；None = 退回原来的翻页。"""
        now = int(time.time())
        mode = state.get("cm_mode")
        last = int(state.get("max_id") or 0)
        if not (state.get("done_initial") and last > 0 and mode in _RANK):
            return None, {}
        if 0 <= now - int(state.get("cm_nolatest") or 0) < NOLATEST_RETRY:
            return None, {}
        if mode == "all":
            ok = want
        elif mode == "user":
            ok = (want and cm_aid is not None and bool(state.get("cm_note"))
                  and 0 <= now - int(state.get("cm_all_try") or 0) < ALL_RETRY)
        else:
            ok = not want
        if not ok or (mode != "all" and int(state.get("cm_account") or 0) != (cm_aid or 0)):
            return None, {}
        try:
            items = self._latest(mode, cm_aid, last)
        except SourceError as e:
            code = getattr(e, "cm_code", None)
            if code == 404:
                return None, {"cm_nolatest": now}
            if code == 403:
                return None, {}
            raise
        if len(items) >= PAGE:   # 新信太多（可能还有更早的没返回）：照原来翻页补齐
            return None, {}
        out, unread, top = [], {}, last
        for it in items:
            eid = int(it["emailId"])
            if eid <= last:
                continue
            top = max(top, eid)
            unread[str(eid)] = str(it.get("unread")) == "0"
            if it.get("isDel") or str(eid) in ctx.known_keys:
                continue
            out.append(self._unified(it))
        ua = int(state.get("cm_unread_at") or 0)
        if not (0 <= now - ua < UNREAD_TTL):
            try:
                for it in self._page(mode, cm_aid, None, full=0):
                    unread.setdefault(str(int(it["emailId"])), str(it.get("unread")) == "0")
                ua = now
            except SourceError:
                pass   # 已读状态下一轮再同步，不挡收新信
        new_state = dict(state, max_id=top, cm_unread_at=ua, cm_nolatest=0)
        new_state.pop("_sync", None)
        return SyncResult(out, new_state, unread, None, reset=False, initial=False), {}

    def _first_page(self, want, cm_aid):
        """按设置取第一页，决定实际模式。返回 (mode, note, items)。"""
        if want:
            try:
                return "all", "", self._page("all", cm_aid, None)
            except SourceError as e:
                note = self._no_all(e)
                if note is None:
                    raise
            if cm_aid is None:
                raise SourceError("config", note + "；而这个用户名下还没有邮箱地址")
            return "user", note, self._page("user", cm_aid, None)
        return "one", "", self._page("one", cm_aid, None)

    def test_connection(self):
        self._login()
        rows = self._addresses()
        want = want_all(self.cfg)
        hit = None
        try:
            hit = self._pick(rows)
        except SourceError:
            if not want:
                raise
        if not hit and not want:
            raise SourceError("config", "这个 cloud-mail 用户名下还没有邮箱地址")
        admin = False
        try:
            me = self.api("GET", "/api/my/loginUserInfo") or {}
            perms = me.get("permKeys") or []
            admin = me.get("type") == 0 or "*" in perms
        except SourceError:
            pass
        warn = ""
        if want:
            mode, note, _ = self._first_page(True, int(hit["accountId"]) if hit else None)
            if mode == "all":
                info = "连接成功：可以显示这个 cloud-mail 服务下所有地址的邮件（用户名下 %d 个地址，发信默认用 %s）" % (
                    len(rows), (hit or {}).get("email") or self.email)
            else:
                info = "连接成功：只能显示用户名下 %d 个地址的邮件" % len(rows)
                warn = note
            if admin and mode == "all":
                warn = "这是 cloud-mail 管理员账号，权限很大：工作台只读邮件列表、用自己名下的地址发信，不会删改；不需要「所有地址」时建议换普通用户"
        else:
            info = "连接成功：找到 %d 个邮箱地址，收取 %s" % (len(rows), hit.get("email"))
            if admin:
                warn = "这是 cloud-mail 管理员账号：建议在 cloud-mail 里单独建一个普通用户给工作台用，权限更小更安全"
        return {"ok": True, "info": info, "warn": warn, "addresses": [str(r.get("email") or "")[:120] for r in rows][:30]}

    def _unified(self, it):
        html_body = it.get("content") or ""
        text = it.get("text") or ""
        if not isinstance(html_body, str):
            html_body = ""
        if not isinstance(text, str):
            text = ""
        state = "full"
        if len(html_body) > mime.HTML_MAX:
            html_body, state = html_body[:mime.HTML_MAX], "partial"
        if len(text) > mime.TEXT_MAX:
            text, state = text[:mime.TEXT_MAX], "partial"
        if not text and html_body:
            text = mime.html_to_text(html_body)
        atts = []
        for i, a in enumerate((it.get("attList") or [])[:mime.ATTS_MAX]):
            if not isinstance(a, dict):
                continue
            name = re.sub(r"[\\/\x00-\x1f\x7f]", "_", str(a.get("filename") or "附件-%d" % (i + 1)))[:180]
            try:
                size = int(a.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            ref = str(a.get("key") or "")[:300]
            atts.append({"idx": i, "name": name, "mime": str(a.get("mimeType") or "application/octet-stream")[:100],
                         "size": size, "cid": str(a.get("contentId") or "")[:200], "inline": False, "ref": ref,
                         "att_id": a.get("attId")})
        to = it.get("toEmail") or ""
        return {"key": str(int(it["emailId"])), "date": _cm_time(it.get("createTime")),
                "from_name": mime.clean(mime.decode_header_value(it.get("name") or ""), 120),
                "from_addr": mime.clean(str(it.get("sendEmail") or ""), 254),
                "to": mime.clean(str(to), 500), "cc": "",
                "subject": mime.clean(mime.decode_header_value(it.get("subject") or ""), 500),
                "msgid": "", "size": len(html_body) + len(text), "text": mime.clean(text, mime.TEXT_MAX + 1),
                "html": html_body, "atts": atts, "inline": {}, "has_att": bool(atts),
                "body_state": state, "snippet": mime.snippet_of(text), "unread": str(it.get("unread")) == "0"}

    def sync(self, state, ctx):
        state = dict(state or {})
        quick = bool(getattr(ctx, "quick", False))
        rows = self._addresses_cached(quick)
        want = want_all(self.cfg)
        try:
            hit = self._pick(rows)
        except SourceError:
            if not want:
                raise
            hit = None   # 看全部地址时，「收取地址」填错不挡收信（发信时再报）
        if not hit and not want:
            raise SourceError("config", "这个 cloud-mail 用户名下还没有邮箱地址")
        cm_aid = int(hit["accountId"]) if hit else None
        extra = {}
        if quick:
            res, extra = self._quick_latest(state, want, cm_aid, ctx)
            if res is not None:
                return res
        all_try = int(state.get("cm_all_try") or 0)
        if (quick and want and cm_aid is not None and state.get("cm_mode") == "user" and state.get("cm_note")
                and 0 <= time.time() - all_try < ALL_RETRY):
            # 刚被拒过：快速轮询时先不再试 allEmail，直接按 user 取（1 个请求）；到点或用户点「立即同步」再试
            mode, note, items = "user", str(state.get("cm_note") or ""), self._page("user", cm_aid, None)
        else:
            if want:
                all_try = int(time.time())
            mode, note, items = self._first_page(want, cm_aid)
        had = bool(state.get("done_initial") or state.get("max_id"))
        prev = state.get("cm_mode") if state.get("cm_mode") in _RANK else ("one" if had else mode)
        narrow = _RANK[mode] < _RANK[prev]
        widen = _RANK[mode] > _RANK[prev]
        moved = mode != "all" and bool(state.get("cm_account")) and int(state.get("cm_account")) != cm_aid
        reset = had and (narrow or moved)
        last = 0 if (reset or widen) else int(state.get("max_id") or 0)
        initial = reset or widen or not state.get("done_initial")
        cutoff = time.time() - max(1, int(ctx.days)) * 86400
        cap = int(ctx.max_msgs) if initial else int(ctx.limits.get("max_new", 1000))
        out, unread, cursor, top, stop = [], {}, None, last, False
        first_page = True
        for n in range(PAGES_MAX):
            if ctx.cancelled() or ctx.late():
                break
            if n:
                items = self._page(mode, cm_aid, cursor)
            if not items:
                break
            for it in items:
                eid = int(it["emailId"])
                if first_page:
                    unread[str(eid)] = str(it.get("unread")) == "0"
                if it.get("isDel"):
                    continue
                if eid <= last and not initial:
                    stop = True
                    break
                if initial and _cm_time(it.get("createTime")) < cutoff:
                    stop = True
                    break
                if str(eid) in ctx.known_keys and not reset:
                    top = max(top, eid)   # 已存过的也算见过（2026-12-08：否则模式变宽后 max_id 停在 0，快速轮询用不上增量接口）
                    continue
                out.append(self._unified(it))
                top = max(top, eid)
                if len(out) >= cap:
                    stop = True
                    break
            first_page = False
            if stop or len(items) < PAGE:
                break
            cursor = int(items[-1]["emailId"])
        cut = ctx.cancelled() or ctx.late()
        own = sorted({str(r.get("email") or "").strip().lower() for r in rows if r.get("email")})[:30]
        new_state = {"cm_account": cm_aid or 0, "max_id": max(top, last),
                     "done_initial": (not cut) if initial else True,
                     "cm_mode": mode, "cm_want": "all" if want else "one", "cm_note": note[:300], "cm_own": own,
                     "cm_all_try": all_try, "cm_unread_at": int(time.time()),
                     "cm_nolatest": int(extra.get("cm_nolatest") or state.get("cm_nolatest") or 0)}
        if initial and cut:
            new_state["max_id"] = last   # 回填被打断：下一轮重来（已存的按 key 跳过）
        return SyncResult(out, new_state, unread, None, reset=reset, initial=initial)

    def fetch_body(self, key):
        raise SourceError("unsupported", "cloud-mail 的正文在同步时已经取全了")

    def fetch_attachment(self, key, idx, atts=None):
        att = None
        for a in atts or []:
            if a.get("idx") == idx:
                att = a
        if not att or not att.get("ref"):
            raise SourceError("unsupported", "这个附件只能在 cloud-mail 网页里下载")
        ref = att["ref"].lstrip("/")
        if ".." in ref.split("/") or re.search(r"[\s\\?#]", ref):
            raise SourceError("unsupported", "附件地址不对")
        if att.get("size") and int(att["size"]) > ATT_MAX:
            raise SourceError("too_large", "附件太大，请在 cloud-mail 网页里下载")
        if ref.startswith("oss/"):
            ref = ref[4:]
        path = "/oss/" + urllib.parse.quote(ref, safe="/._-")
        try:
            blob, ctype = self.api("GET", path, raw=True, limit=ATT_MAX)
        except SourceError as e:
            if e.kind == "config" and "404" in e.msg:
                raise SourceError("protocol", "cloud-mail 上找不到这个附件了（可能已被删除）")
            raise
        return att["name"], att.get("mime") or (ctype.split(";")[0] if ctype else "application/octet-stream"), blob

    def delete(self, key, to_addr=""):
        """永久删除一封（2026-12-03）。cloud-mail 没有按封恢复的接口，调用方必须先让用户确认。
        收件地址在登录用户名下 -> DELETE /api/email/delete；不在 -> DELETE /api/allEmail/delete（要管理员权限）。"""
        key = str(key or "")
        if not key.isdigit():
            raise SourceError("config", "邮件编号不对")
        own = {str(r.get("email") or "").strip().lower() for r in self._addresses()}
        to = bare_addr(to_addr)
        mine = (not to) or to in own
        path = "/api/email/delete" if mine else "/api/allEmail/delete"
        try:
            self.api("DELETE", path, {"emailIds": key}, expire=(401,))
        except SourceError as e:
            code = getattr(e, "cm_code", None)
            if code in (403, 401) or (e.kind == "protocol" and e.msg.startswith("cloud-mail 返回错误：")):
                why = e.msg[len("cloud-mail 返回错误："):] if e.msg.startswith("cloud-mail 返回错误：") else e.msg
                raise SourceError("unsupported", "cloud-mail 拒绝删除：%s（%s）" % (
                    why[:80], "这个账号的角色没有「邮件删除」权限" if mine else
                    "这封是别的用户名下或没人认领的地址收的，要管理员的「全部邮件 · 删除」权限"))
            if code == 404:
                raise SourceError("unsupported", "这个 cloud-mail 版本没有删除接口（404）")
            raise
        return {"ok": True, "path": path}

    def send(self, draft, files=None):
        """发一封草稿（2026-12-02）。只认 JSON code 401 为令牌过期（403 是 cloud-mail 的业务拒绝：禁止发件 / 额度满）。
        files = [(文件名, mime, bytes)]（sender 已经准备好、核过大小）。"""
        import base64
        import html as _h
        files = files or []
        if len(files) > 10:
            raise SourceError("unsupported", "cloud-mail 一封最多带 10 个附件（它自己的限制），现在有 %d 个" % len(files))
        rows = self._addresses()
        # 回信 / 转发默认用原邮件的收件地址发（2026-12-03）：cloud-mail 只许用登录用户自己名下的地址发信，
        # 不在名下（别的用户的、没人认领的地址）就用账号地址，结果里 from_fallback 标出来
        want_from = bare_addr(draft.get("send_from"))
        hit = next((r for r in rows if str(r.get("email") or "").strip().lower() == want_from), None) if want_from else None
        fallback = bool(want_from and not hit)
        if not hit:
            hit = self._pick(rows)
        if not hit:
            raise SourceError("config", "这个 cloud-mail 用户名下还没有邮箱地址，发不了信")
        to = [r["addr"] for r in draft.get("to") or [] if r.get("addr")]
        cc = [r["addr"] for r in draft.get("cc") or [] if r.get("addr")]
        if not to:
            raise SourceError("config", "还没填收件人")
        text = draft.get("text") or ""
        body = {"accountId": int(hit["accountId"]), "receiveEmail": to, "ccEmail": cc, "bccEmail": [],
                "subject": draft.get("subject") or "（无主题）", "text": text,
                "content": "<div style=\"white-space:pre-wrap\">%s</div>" % _h.escape(text),
                "attachments": [{"filename": n, "content": base64.b64encode(b).decode("ascii"), "size": len(b),
                                 "contentType": t, "mimeType": t, "type": t} for n, t, b in files],
                "sendType": "", "emailId": 0}
        key = str(draft.get("reply_key") or "")
        if key.isdigit() and draft.get("reply_to"):
            body["sendType"], body["emailId"] = "reply", int(key)
        try:
            data = self.api("POST", "/api/email/send", body=body, expire=(401,))
        except SourceError as e:
            if e.kind == "protocol" and e.msg.startswith("cloud-mail 返回错误："):
                raise SourceError("unsupported", "cloud-mail 拒绝发信：" + e.msg[len("cloud-mail 返回错误："):] +
                                  "（可能是管理员关了发件功能、你的角色不允许发件、今天的额度用完，或没配 Resend / Cloudflare 发信）")
            raise
        n = len(data) if isinstance(data, list) else 1
        return {"ok": True, "records": n, "from": str(hit.get("email") or "")[:254], "from_fallback": fallback,
                "from_wanted": want_from}
