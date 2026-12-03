"""通用 IMAP（SSL / STARTTLS）适配器：Gmail（应用专用密码）、QQ、163、126、腾讯企业邮、自定义服务器。

- 只读收件箱 INBOX（EXAMINE / SELECT readonly + BODY.PEEK，不改服务器上的已读状态；账号勾了「打开时标记已读」才 STORE \\Seen）。
- 增量：UIDVALIDITY + UID。首次（或 UIDVALIDITY 变了）只回填最近 days 天、最多 max_msgs 封；之后只拉比上次最大 UID 大的。
- 每轮顺带查一次已缓存范围内还在的 UID 和未读 UID（UID SEARCH UID n:* [UNSEEN]），同步服务器上的已读 / 删除。
- 小邮件（≤ BODY_SYNC_MAX）同步时取整封解析；大的只取信头（body_state=lazy），打开时再取，超过 MSG_FETCH_MAX 不取。
- 不支持明文 IMAP（143 不加密）：密码会明文过网，一律要求 SSL 或 STARTTLS。
- 出错都转成 SourceError（auth / network / timeout / protocol），消息里不带密码。
- Gmail 账号 auth="oauth"（用 Google 登录）时用 AUTHENTICATE XOAUTH2 + access token（packs/mail/oauth.py 负责刷新）；
  认证被拒先强制刷新令牌再试一次，还不行 = SourceError("reauth")（要用户重新登录）。
- 移到垃圾箱 / 撤销（2026-12-03，trash() / untrash()，由 packs/mail/trash.py 调）：**绝不永久删除**。
  垃圾箱按 LIST 的 \\Trash 特殊用途属性找（Gmail 中文界面的「[Gmail]/已删除邮件」也带这个属性，所以不写死名字），
  没有就按常见名字（TRASH_NAMES：Trash / Deleted Messages / Deleted Items / 已删除 …，比较时按 IMAP 修改版 UTF-7）；
  都找不到 = SourceError("unsupported")，什么也不动。登录后重新问一次 CAPABILITY（Gmail 登录前不报 MOVE / UIDPLUS）。
  有 MOVE：UID MOVE。没有：UID COPY → UID STORE +FLAGS.SILENT (\\Deleted) → 有 UIDPLUS 就 UID EXPUNGE 只删这一封；
  没有 UIDPLUS 时先 UID SEARCH DELETED，收件箱里只有这一封标了删除才 EXPUNGE，否则不 EXPUNGE（mode "flagged"：
  原信留在收件箱标着删除，免得把别的客户端标了删除、还没清除的信一起清掉）。
  撤销：在垃圾箱里按 COPYUID 给的 UID（还在且 Message-ID 对得上）或按 Message-ID（UID SEARCH HEADER Message-ID）找回这封，
  移回原文件夹（INBOX）；移回后的新 UID 取 COPYUID，没有就在收件箱按 Message-ID 再搜。flagged 的直接去掉收件箱那封的 \\Deleted。
"""
import imaplib
import re
import socket
import ssl
import time

from packs.mail import mime
from packs.mail.sources import Source, SourceError, SyncResult

TIMEOUT = 30
BODY_SYNC_MAX = 3 * 1024 * 1024       # 同步时整封取的上限
MSG_FETCH_MAX = 30 * 1024 * 1024      # 打开 / 下附件时整封取的上限
META_BATCH = 100
BODY_BATCH_BYTES = 8 * 1024 * 1024
BODY_BATCH_N = 15
HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\Z")

PRESETS = {
    "gmail": {"label": "Gmail", "host": "imap.gmail.com", "port": 993, "security": "ssl", "pw_label": "应用专用密码",
              "help": "Gmail 要用「应用专用密码」（16 位），不是 Google 登录密码：先在 Google 账号 → 安全 开启「两步验证」，"
                      "再打开 myaccount.google.com/apppasswords 生成一个（名称随便填，如「工作台」），复制粘贴到这里（空格可留可去）。"
                      "改了 Google 密码后旧的应用专用密码会失效，要重新生成。另外在 Gmail 网页 设置 → 转发和 POP/IMAP 里确认 IMAP 已开启。",
              "domains": ("gmail.com", "googlemail.com")},
    "qq": {"label": "QQ 邮箱", "host": "imap.qq.com", "port": 993, "security": "ssl", "pw_label": "授权码",
           "help": "QQ 邮箱要用「授权码」，不是 QQ 密码：网页版 设置 → 账号 → POP3/IMAP/SMTP 服务，开启「IMAP/SMTP 服务」，按提示发短信后得到授权码。",
           "domains": ("qq.com", "foxmail.com", "vip.qq.com")},
    "163": {"label": "163 邮箱", "host": "imap.163.com", "port": 993, "security": "ssl", "pw_label": "授权码",
            "help": "163 邮箱要用「授权码」：网页版 设置 → POP3/SMTP/IMAP，开启「IMAP/SMTP 服务」，新增授权密码。",
            "domains": ("163.com",)},
    "126": {"label": "126 邮箱", "host": "imap.126.com", "port": 993, "security": "ssl", "pw_label": "授权码",
            "help": "126 邮箱要用「授权码」：网页版 设置 → POP3/SMTP/IMAP，开启「IMAP/SMTP 服务」，新增授权密码。",
            "domains": ("126.com", "yeah.net")},
    "exmail": {"label": "腾讯企业邮", "host": "imap.exmail.qq.com", "port": 993, "security": "ssl", "pw_label": "密码或客户端专用密码",
               "help": "腾讯企业邮：管理员要允许 IMAP；开了微信安全登录的账号要在 设置 → 微信绑定 里生成「客户端专用密码」。",
               "domains": ()},
    "custom": {"label": "其他 IMAP", "host": "", "port": 993, "security": "ssl", "pw_label": "密码",
               "help": "填邮箱服务商给的 IMAP 服务器地址和端口（一般 993 SSL；143 要选 STARTTLS）。不支持不加密的连接。",
               "domains": ()},
}
TRASH_NAMES = ("Trash", "Deleted Messages", "Deleted Items", "Deleted", "Deleted Mail", "INBOX.Trash", "INBOX/Trash",
               "INBOX.Deleted Messages", "INBOX.Deleted Items", "[Gmail]/Trash", "[Google Mail]/Trash", "已删除", "已删除邮件")
MSGID_RE = re.compile(r"<[^<>\s\"\\]{1,250}>\Z")
UNSUPPORTED = {"outlook": "Outlook / Hotmail / Live 个人邮箱已经关闭了密码方式的 IMAP（只认 OAuth 登录），这一版接不了；"
                          "可以在 Outlook 网页版设置里把邮件自动转发到 Gmail / QQ 再接。"}
_ID_HOSTS = ("163.com", "126.com", "yeah.net", "188.com")


def preset_for_email(addr):
    dom = str(addr or "").rsplit("@", 1)[-1].lower()
    for k, p in PRESETS.items():
        if dom in p.get("domains", ()):
            return k
    if dom in ("outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.cn"):
        return "outlook"
    return ""


def _auth_hint(preset, raw):
    low = raw.lower()
    if preset == "gmail":
        if "application-specific" in low or "app password" in low or "web login required" in low:
            return "Gmail 要求用「应用专用密码」：开两步验证后在 myaccount.google.com/apppasswords 生成"
        return "Gmail 认证失败：确认填的是「应用专用密码」（不是 Google 密码），改过 Google 密码要重新生成"
    if preset in ("qq", "163", "126"):
        return "认证失败：确认已在网页版开启 IMAP 服务，并填的是「授权码」不是登录密码"
    if "unsafe login" in low:
        return "服务器拒绝了这个客户端（Unsafe Login），请在邮箱网页版开启 IMAP 并使用授权码"
    return "认证失败：邮箱地址或密码不对，或服务商没开启 IMAP"


def _safe_server_msg(e):
    s = str(e)
    if isinstance(e.args[0] if e.args else None, bytes):
        s = e.args[0].decode("utf-8", "replace")
    s = re.sub(r"\s+", " ", s)
    return s[:160]


class ImapSource(Source):
    kind = "imap"
    supports_mark_read = True

    def __init__(self, cfg, secret):
        Source.__init__(self, cfg, secret)
        self.M = None
        self.preset = cfg.get("preset") or "custom"
        self.host = str(cfg.get("host") or "").strip()
        try:
            self.port = int(cfg.get("port") or 993)
        except (TypeError, ValueError):
            self.port = 0
        self.security = cfg.get("security") or "ssl"
        self.user = str(cfg.get("user") or cfg.get("email") or "").strip()
        self.folder = "INBOX"
        self.uidnext = 0
        self.oauth = cfg.get("auth") == "oauth"
        self.aid = str(cfg.get("id") or "")

    # ---------------------------------------------------------------- 连接
    def _check(self):
        if not self.host or not HOST_RE.match(self.host) or len(self.host) > 253:
            raise SourceError("config", "IMAP 服务器地址不对")
        if not 1 <= self.port <= 65535:
            raise SourceError("config", "端口要是 1–65535")
        if self.security not in ("ssl", "starttls"):
            raise SourceError("config", "只支持 SSL 或 STARTTLS 加密连接")
        if not self.user:
            raise SourceError("config", "还没填邮箱地址 / 用户名")
        if not self.secret and not self.oauth:
            raise SourceError("config", "还没填密码 / 授权码")

    def connect(self):
        if self.M is not None:
            return self.M
        self._check()
        self.connect_raw()
        try:
            self._id()
            self._login()
        except BaseException:
            self.close()
            raise
        return self.M

    def connect_raw(self):
        """只建连接（SSL / STARTTLS），不登录。"""
        ctx = ssl.create_default_context()
        try:
            if self.security == "ssl":
                M = imaplib.IMAP4_SSL(self.host, self.port, ssl_context=ctx, timeout=TIMEOUT)
            else:
                M = imaplib.IMAP4(self.host, self.port, timeout=TIMEOUT)
                M.starttls(ssl_context=ctx)
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "连接 %s:%d 超时" % (self.host, self.port))
        except ssl.SSLCertVerificationError:
            raise SourceError("network", "服务器证书校验失败（%s）" % self.host)
        except ssl.SSLError as e:
            raise SourceError("network", "加密连接失败：%s（端口和加密方式是否对应？993 选 SSL，143 选 STARTTLS）" % str(e)[:80])
        except socket.gaierror:
            raise SourceError("network", "找不到服务器 %s（地址写错了，或服务器上网络 / DNS 不通）" % self.host)
        except imaplib.IMAP4.error as e:
            raise SourceError("protocol", "服务器不支持：%s" % _safe_server_msg(e))
        except OSError as e:
            raise SourceError("network", "连不上 %s:%d（%s）" % (self.host, self.port, (e.strerror or str(e))[:60]))
        self.M = M
        return M

    def _id(self):
        """163 / 126 系要求先发 IMAP ID，否则 SELECT 报 Unsafe Login。别的服务器有 ID 能力也发，出错忽略。"""
        M = self.M
        caps = getattr(M, "capabilities", ()) or ()
        if not (self.host.endswith(_ID_HOSTS) or "ID" in caps):
            return
        try:
            imaplib.Commands.setdefault("ID", ("NONAUTH", "AUTH", "SELECTED"))
            M._simple_command("ID", '("name" "workbench" "version" "1.0" "vendor" "wbp")')
        except Exception:
            pass

    def _login(self):
        if self.oauth:
            return self._login_oauth()
        M = self.M
        pw = self.secret.replace(" ", "") if self.preset == "gmail" else self.secret
        try:
            try:
                M.login(self.user, pw)
            except UnicodeEncodeError:   # 非 ASCII 密码：改用 AUTHENTICATE PLAIN（UTF-8）
                M.authenticate("PLAIN", lambda _: ("\0%s\0%s" % (self.user, pw)).encode("utf-8"))
        except imaplib.IMAP4.error as e:
            raise SourceError("auth", _auth_hint(self.preset, _safe_server_msg(e)))
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "登录超时")
        except OSError as e:
            raise SourceError("network", "登录时连接断开（%s）" % str(e)[:60])

    def _login_oauth(self):
        from packs.mail import oauth
        for attempt in (0, 1):
            token = oauth.access_token(self.aid, force=bool(attempt))   # reauth / network 直接往外抛
            sent = []

            def cb(_challenge):
                # 第一次回认证串；服务器回错误详情（base64 JSON）时按 RFC 7628 回空行结束
                if sent:
                    return b""
                sent.append(1)
                return oauth.xoauth2(self.user, token).encode("utf-8")
            try:
                self.M.authenticate("XOAUTH2", cb)
                return
            except imaplib.IMAP4.error as e:
                oauth.forget(self.aid)
                if attempt:
                    print("[mail] 账号 %s XOAUTH2 被拒：%s" % (self.aid, _safe_server_msg(e)[:80]), flush=True)
                    raise SourceError("reauth", "Gmail 拒绝了 Google 登录的令牌（授权可能被撤销或没勾选邮件权限），请点「重新登录」")
                # 令牌可能刚被撤销 / 过期：连接已处于失败状态，重连后用新令牌再试一次
                try:
                    self.M.logout()
                except Exception:
                    pass
                self.M = None
                self.connect_raw()
            except (socket.timeout, TimeoutError):
                raise SourceError("timeout", "登录超时")
            except OSError as e:
                raise SourceError("network", "登录时连接断开（%s）" % str(e)[:60])

    def _select(self, readonly=True):
        M = self.connect()
        try:
            typ, data = M.select(self.folder, readonly=readonly)
        except imaplib.IMAP4.error as e:
            msg = _safe_server_msg(e)
            if "unsafe" in msg.lower():
                raise SourceError("auth", _auth_hint(self.preset, msg))
            raise SourceError("protocol", "打不开收件箱：%s" % msg)
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "打开收件箱超时")
        except OSError as e:
            raise SourceError("network", "连接断开（%s）" % str(e)[:60])
        if typ != "OK":
            msg = (data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else str(data))[:120]
            if "unsafe" in msg.lower():
                raise SourceError("auth", _auth_hint(self.preset, msg))
            raise SourceError("protocol", "打不开收件箱：%s" % msg)
        uv = None
        self.uidnext = 0
        try:
            _, v = M.response("UIDNEXT")
            if v and v[0]:
                self.uidnext = int(v[0])
        except Exception:
            self.uidnext = 0
        try:
            _, v = M.response("UIDVALIDITY")
            if v and v[0]:
                uv = int(v[0])
        except Exception:
            uv = None
        if uv is None:
            try:
                typ, st = M.status(self.folder, "(UIDVALIDITY)")
                m = re.search(rb"UIDVALIDITY\s+(\d+)", st[0] if st and isinstance(st[0], bytes) else b"")
                uv = int(m.group(1)) if m else 0
            except Exception:
                uv = 0
        return uv

    def _uid(self, *args):
        try:
            typ, data = self.M.uid(*args)
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "服务器响应超时")
        except imaplib.IMAP4.abort as e:
            raise SourceError("network", "连接被服务器断开：%s" % _safe_server_msg(e))
        except imaplib.IMAP4.error as e:
            raise SourceError("protocol", "服务器返回错误：%s" % _safe_server_msg(e))
        except OSError as e:
            raise SourceError("network", "连接断开（%s）" % str(e)[:60])
        if typ != "OK":
            raise SourceError("protocol", "服务器返回 %s" % typ)
        return data

    def _search(self, *criteria):
        data = self._uid("SEARCH", None, *criteria)
        out = []
        for chunk in data or []:
            if isinstance(chunk, bytes):
                out += [int(x) for x in chunk.split() if x.isdigit()]
        return out

    def close(self):
        M, self.M = self.M, None
        if M is None:
            return
        try:
            M.logout()
        except Exception:
            try:
                M.shutdown()
            except Exception:
                pass

    # ---------------------------------------------------------------- 统一接口
    def test_connection(self):
        try:
            uv = self._select(True)
            n = None
            try:
                ex = self.M.response("EXISTS")[1]
                n = int(ex[-1]) if ex and ex[-1] else None
            except Exception:
                n = None
            info = "连接成功：%s 登录正常，收件箱可读" % self.user + ("（共 %d 封）" % n if n is not None else "")
            return {"ok": True, "info": info, "uidvalidity": uv}
        finally:
            self.close()

    @staticmethod
    def _parse_fetch(data):
        """M.uid("FETCH") 的返回 -> {uid: {"flags", "size", "idate", "body"}}。"""
        out = {}
        for item in data or []:
            if isinstance(item, tuple) and len(item) >= 2:
                head, lit = item[0], item[1]
            elif isinstance(item, bytes):
                head, lit = item, None
            else:
                continue
            if not isinstance(head, bytes):
                continue
            m = re.search(rb"UID (\d+)", head)
            if not m:
                continue
            uid = int(m.group(1))
            d = out.setdefault(uid, {"flags": b"", "size": 0, "idate": None, "body": None})
            mf = re.search(rb"FLAGS \(([^)]*)\)", head)
            if mf:
                d["flags"] = mf.group(1)
            ms = re.search(rb"RFC822\.SIZE (\d+)", head)
            if ms:
                d["size"] = int(ms.group(1))
            mi = re.search(rb'INTERNALDATE "([^"]+)"', head)
            if mi:
                try:
                    d["idate"] = int(time.mktime(imaplib.Internaldate2tuple(b'INTERNALDATE "' + mi.group(1) + b'"')))
                except Exception:
                    d["idate"] = None
            if lit is not None and (b"BODY[" in head):
                d["body"] = lit
        return out

    def _meta(self, uids):
        out = {}
        for i in range(0, len(uids), META_BATCH):
            part = uids[i:i + META_BATCH]
            data = self._uid("FETCH", ",".join(str(u) for u in part), "(UID FLAGS RFC822.SIZE INTERNALDATE)")
            out.update(self._parse_fetch(data))
        return out

    def _unified(self, uv, uid, meta, raw, headers_only):
        m = mime.parse_message(raw or b"", headers_only=headers_only, size=meta.get("size") or len(raw or b""),
                               internal_date=meta.get("idate"))
        m["key"] = "%d:%d" % (uv, uid)
        m["unread"] = b"\\Seen" not in (meta.get("flags") or b"")
        return m

    def sync(self, state, ctx):
        uv = self._select(True)
        state = dict(state or {})
        reset = bool(state.get("uidvalidity")) and int(state.get("uidvalidity") or 0) != uv
        last = int(state.get("last_uid") or 0) if not reset else 0
        initial = reset or not state.get("uidvalidity") or not state.get("done_initial")
        if initial:
            # 月份名必须是英文缩写（不受系统 locale 影响）
            mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
            t = time.gmtime(time.time() - max(1, int(ctx.days)) * 86400)
            since = "%02d-%s-%04d" % (t.tm_mday, mon[t.tm_mon - 1], t.tm_year)
            uids = sorted(set(self._search("SINCE", since)))
            uids = uids[-int(ctx.max_msgs):]
            if not reset:   # 上一轮回填被打断：已经存下的不再拉
                have = ctx.known_keys
                uids = [u for u in uids if "%d:%d" % (uv, u) not in have]
        else:
            uids = sorted(u for u in set(self._search("UID", "%d:*" % (last + 1))) if u > last)
            uids = uids[-int(ctx.limits.get("max_new", 1000)):]
        new_msgs = []
        top = last
        if uids:
            meta = self._meta(uids)
            small, big = [], []
            for u in uids:
                if u not in meta:
                    continue
                (small if (meta[u]["size"] or 0) <= BODY_SYNC_MAX else big).append(u)
            # 小的整封取（按批），大的只取信头
            batch, bsize = [], 0
            done_uids = set()

            def flush(b):
                if not b:
                    return
                data = self._uid("FETCH", ",".join(str(x) for x in b), "(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[])")
                got = self._parse_fetch(data)
                for x in b:
                    g = got.get(x)
                    if not g or g.get("body") is None:
                        continue
                    mm = dict(meta[x])
                    mm.update({k: v for k, v in g.items() if v not in (None, b"", 0)})
                    new_msgs.append(self._unified(uv, x, mm, g["body"], False))
                    done_uids.add(x)
            for u in small:
                if ctx.cancelled() or ctx.late():
                    break
                batch.append(u)
                bsize += meta[u]["size"] or 0
                if len(batch) >= BODY_BATCH_N or bsize >= BODY_BATCH_BYTES:
                    flush(batch)
                    batch, bsize = [], 0
            if not (ctx.cancelled() or ctx.late()):
                flush(batch)
            for i in range(0, len(big), 20):
                if ctx.cancelled() or ctx.late():
                    break
                part = big[i:i + 20]
                data = self._uid("FETCH", ",".join(str(x) for x in part), "(UID BODY.PEEK[HEADER])")
                got = self._parse_fetch(data)
                for x in part:
                    g = got.get(x)
                    if g and g.get("body") is not None:
                        new_msgs.append(self._unified(uv, x, meta[x], g["body"], True))
                        done_uids.add(x)
            # 游标只推进到「连续拉完」的最大 UID：中途超时 / 被取消的，下一轮从没拉到的那封接着拉
            for u in uids:
                if u in done_uids or u not in meta:
                    top = max(top, u)
                else:
                    break
        # 已缓存范围内：服务器上还在的、未读的（同步删除和已读）
        unread, present = {}, None
        known = [k for k in ctx.known_keys if k.startswith("%d:" % uv)]
        if known and not reset and not (ctx.cancelled() or ctx.late()):
            lo = min(int(k.split(":", 1)[1]) for k in known)
            alive = set(self._search("UID", "%d:*" % lo))
            unseen = set(self._search("UID", "%d:*" % lo, "UNSEEN"))
            present = set()
            for k in known:
                u = int(k.split(":", 1)[1])
                if u in alive:
                    present.add(k)
                    unread[k] = u in unseen
            # 本轮新拉的（UID 大于 lo）也在 alive 里，不用管
        cut = ctx.cancelled() or ctx.late()
        if initial and not cut and self.uidnext:
            # 回填只看最近 days 天：更早的老邮件不再当「新邮件」拉（下一轮从 UIDNEXT 起）
            top = max(top, self.uidnext - 1)
        new_state = {"uidvalidity": uv, "last_uid": top, "done_initial": (not cut) if initial else True}
        return SyncResult(new_msgs, new_state, unread, present, reset=reset, initial=initial)

    def _key(self, key):
        try:
            uv, uid = str(key).split(":", 1)
            return int(uv), int(uid)
        except (ValueError, AttributeError):
            raise SourceError("config", "邮件编号不对")

    def _raw(self, key):
        uv, uid = self._key(key)
        cur = self._select(True)
        if cur != uv:
            raise SourceError("protocol", "邮箱在服务器上被重建过（UIDVALIDITY 变了），请先「立即同步」")
        meta = self._meta([uid]).get(uid)
        if not meta:
            raise SourceError("protocol", "这封邮件在服务器上已经不在了（被删除或移走）")
        if (meta["size"] or 0) > MSG_FETCH_MAX:
            raise SourceError("too_large", "邮件太大（%.1f MB），请到邮箱网页版查看" % (meta["size"] / 1048576.0))
        got = self._parse_fetch(self._uid("FETCH", str(uid), "(UID BODY.PEEK[])")).get(uid)
        if not got or got.get("body") is None:
            raise SourceError("protocol", "服务器没返回邮件内容")
        return uv, uid, meta, got["body"]

    def fetch_body(self, key):
        try:
            uv, uid, meta, raw = self._raw(key)
            return self._unified(uv, uid, meta, raw, False)
        finally:
            self.close()

    def fetch_attachment(self, key, idx):
        try:
            _, _, _, raw = self._raw(key)
            hit = mime.attachment_from_raw(raw, idx)
            if not hit:
                raise SourceError("protocol", "邮件里没有这个附件")
            return hit
        finally:
            self.close()

    def mark_read(self, key):
        uv, uid = self._key(key)
        try:
            cur = self._select(False)
            if cur != uv:
                return False
            self._uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
            return True
        finally:
            self.close()


    # ---------------------------------------------------------------- 移到垃圾箱 / 撤销（2026-12-03）

    def _caps(self):
        M = self.connect()
        got = set()
        try:
            typ, dat = M.capability()
            if typ == "OK":
                for d in dat or []:
                    if isinstance(d, bytes):
                        got |= {x.upper() for x in d.decode("ascii", "replace").split()}
        except Exception:
            pass
        for c in getattr(M, "capabilities", ()) or ():
            got.add(str(c).upper())
        return got

    def _find_trash(self):
        M = self.connect()
        try:
            typ, lines = M.list()
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "列文件夹超时")
        except imaplib.IMAP4.error as e:
            raise SourceError("protocol", "列不出文件夹：%s" % _safe_server_msg(e))
        except OSError as e:
            raise SourceError("network", "连接断开（%s）" % str(e)[:60])
        if typ != "OK":
            raise SourceError("protocol", "列不出文件夹")
        return pick_trash(parse_list(lines))

    def _select_box(self, box, readonly=False):
        """选一个文件夹（box 是已编码的名字）-> UIDVALIDITY。"""
        if box.upper() == "INBOX":
            keep, self.folder = self.folder, "INBOX"
            try:
                return self._select(readonly)
            finally:
                self.folder = keep
        keep, self.folder = self.folder, quote_box(box)
        try:
            return self._select(readonly)
        finally:
            self.folder = keep

    def _msgid_of(self, uid):
        data = self._uid("FETCH", str(uid), "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        got = self._parse_fetch(data).get(uid) or {}
        mm = re.search(rb"(?im)^message-id:\s*(<[^>\r\n]+>)", got.get("body") or b"")
        v = mm.group(1).decode("ascii", "replace") if mm else ""
        return v if MSGID_RE.match(v) else ""

    def _by_msgid(self, msgid):
        if not MSGID_RE.match(msgid or ""):
            return []
        return self._search("HEADER", "Message-ID", quote_box(msgid))

    def _remove_from(self, uid, caps_):
        """原信已复制出去：标 \\Deleted 并只清这一封。-> "expunged" / "flagged"。"""
        self._uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
        if "UIDPLUS" in caps_:
            self._uid("EXPUNGE", str(uid))
            return "expunged"
        others = [u for u in self._search("DELETED") if u != uid]
        if others:
            return "flagged"
        try:
            typ, _ = self.M.expunge()
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "服务器响应超时")
        except imaplib.IMAP4.error as e:
            raise SourceError("protocol", "服务器返回错误：%s" % _safe_server_msg(e))
        except OSError as e:
            raise SourceError("network", "连接断开（%s）" % str(e)[:60])
        return "expunged" if typ == "OK" else "flagged"

    def _move(self, uid, dest, caps_):
        """把当前文件夹里的 uid 移到 dest（已编码的名字）。-> (目标 uidvalidity, 目标 uid, 方式 move|copy|flagged)。"""
        imaplib.Commands.setdefault("MOVE", ("SELECTED",))   # Python 3.9 的 imaplib 可能不认 MOVE
        try:
            self.M.response("COPYUID")   # 清掉上一次留下的
        except Exception:
            pass
        if "MOVE" in caps_:
            data = self._uid("MOVE", str(uid), quote_box(dest))
            tuv, tuid = _copyuid(self.M, data)
            return tuv, tuid, "move"
        data = self._uid("COPY", str(uid), quote_box(dest))
        tuv, tuid = _copyuid(self.M, data)
        how = self._remove_from(uid, caps_)
        return tuv, tuid, ("copy" if how == "expunged" else "flagged")

    def trash(self, key, msgid=""):
        """移到垃圾箱。-> {"gone": True}（服务器上已经没有这封）或撤销要的信息
        {folder, trash, trash_name, uv, uid, tuv, tuid, msgid, mode}。找不到垃圾箱 = SourceError("unsupported")，什么也不动。"""
        uv, uid = self._key(key)
        try:
            trash = self._find_trash()
            if not trash:
                raise SourceError("unsupported", "服务器上找不到垃圾箱文件夹（没有 \\Trash 标记，也没有 Trash / Deleted Messages / "
                                                 "已删除 等常见名字），没有删除这封邮件。请到邮箱网页版删除")
            if trash.upper() == "INBOX":
                raise SourceError("unsupported", "服务器把收件箱标成了垃圾箱，没有删除")
            caps_ = self._caps()
            cur = self._select_box("INBOX", False)
            if cur != uv:
                raise SourceError("protocol", "邮箱在服务器上被重建过（UIDVALIDITY 变了），请先「立即同步」再删")
            if uid not in self._meta([uid]):
                return {"gone": True}
            if not MSGID_RE.match(msgid or ""):
                msgid = self._msgid_of(uid)
            tuv, tuid, mode = self._move(uid, trash, caps_)
            return {"folder": "INBOX", "trash": trash, "trash_name": utf7_decode(trash)[:80], "uv": uv, "uid": uid,
                    "tuv": tuv, "tuid": tuid, "msgid": msgid, "mode": mode}
        finally:
            self.close()

    def untrash(self, info):
        """撤销：把垃圾箱里的这封移回原文件夹。-> {"key": "<uidvalidity>:<uid>"（新位置；不知道就 ""）}。
        垃圾箱里找不到 = SourceError("gone")。"""
        info = info or {}
        folder = info.get("folder") or "INBOX"
        trash = str(info.get("trash") or "")
        msgid = str(info.get("msgid") or "")
        try:
            caps_ = self._caps()
            if info.get("mode") == "flagged":
                uv = self._select_box(folder, False)
                uid = int(info.get("uid") or 0)
                meta = self._meta([uid]).get(uid) if uv == int(info.get("uv") or 0) and uid else None
                if meta and b"\\Deleted" in (meta.get("flags") or b""):
                    self._uid("STORE", str(uid), "-FLAGS.SILENT", "(\\Deleted)")
                    try:   # 垃圾箱里那份副本：标删除（服务器有 UIDPLUS 才清掉，不然留在垃圾箱里也无害）
                        tuv = self._select_box(trash, False)
                        hits = self._in_trash(info, tuv)
                        for t in hits[:1]:
                            self._uid("STORE", str(t), "+FLAGS.SILENT", "(\\Deleted)")
                            if "UIDPLUS" in caps_:
                                self._uid("EXPUNGE", str(t))
                    except SourceError as e:
                        print("[mail] 撤销时清垃圾箱副本没成：%s" % e.msg, flush=True)
                    return {"key": "%d:%d" % (uv, uid)}
            if not trash:
                raise SourceError("gone", "不知道移到了哪个文件夹，撤销不了")
            tuv = self._select_box(trash, False)
            hits = self._in_trash(info, tuv)
            if not hits:
                raise SourceError("gone", "垃圾箱里找不到这封了（可能已被清空、彻底删除或移走）")
            nuv, nuid, _ = self._move(hits[0], folder, caps_)
            uv = self._select_box(folder, True)
            if not (nuid and nuv == uv):
                found = self._by_msgid(msgid)
                nuid = max(found) if found else 0
            return {"key": ("%d:%d" % (uv, nuid)) if nuid else ""}
        finally:
            self.close()

    def _in_trash(self, info, tuv):
        """当前已选中垃圾箱：找回这封 -> [uid]（最多一个）。先认 COPYUID 给的（UIDVALIDITY 没变、还在、Message-ID 对得上），
        再按 Message-ID 搜（多封取最新的）。"""
        msgid = str(info.get("msgid") or "")
        tuid = int(info.get("tuid") or 0)
        if tuid and tuv == int(info.get("tuv") or 0) and tuid in self._meta([tuid]):
            if not msgid or self._msgid_of(tuid) == msgid:
                return [tuid]
        found = self._by_msgid(msgid)
        return [max(found)] if found else []


# ---------------------------------------------------------------- 文件夹名（IMAP 修改版 UTF-7，RFC 3501 5.1.3）
def utf7_encode(s):
    import base64
    out, buf = [], []

    def flush():
        if buf:
            b = base64.b64encode("".join(buf).encode("utf-16-be")).decode("ascii").rstrip("=").replace("/", ",")
            out.append("&" + b + "-")
            del buf[:]
    for ch in s:
        if 0x20 <= ord(ch) <= 0x7e:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def utf7_decode(s):
    """「&XfJT0ZAB-」-> 「已发送」；解不开就原样返回（只用来显示）。"""
    import base64

    def one(m):
        body = m.group(1)
        if not body:
            return "&"
        try:
            b = body.replace(",", "/")
            return base64.b64decode(b + "=" * (-len(b) % 4)).decode("utf-16-be")
        except Exception:
            return m.group(0)
    try:
        return re.sub(r"&([A-Za-z0-9+,]*)-", one, str(s))
    except Exception:
        return str(s)


def parse_list(lines):
    """LIST 的返回 -> [(属性小写串, 名字（原样，已编码）)]。名字是字面量（{n}）的也认。"""
    out = []
    for ln in lines or []:
        lit = None
        if isinstance(ln, tuple):
            ln, lit = ln[0], (ln[1] if len(ln) > 1 else None)
        if not isinstance(ln, bytes):
            continue
        m = re.match(rb'\((?P<f>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s*(?P<n>.*)$', ln.strip())
        if not m:
            continue
        raw = m.group("n").strip()
        if lit is not None and re.fullmatch(rb"\{\d+\}", raw):
            raw = lit
        name = raw.decode("utf-8", "replace").strip()
        if len(name) >= 2 and name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if name:
            out.append((m.group("f").decode("ascii", "replace").lower(), name))
    return out


def pick_trash(folders):
    """先认 \\Trash 特殊用途（RFC 6154），再认常见名字。不选 \\Noselect 的。-> 名字（已编码）或 ""。"""
    ok = [(f, n) for f, n in folders if "\\noselect" not in f and "\\nonexistent" not in f]
    for f, n in ok:
        if "\\trash" in f.split():
            return n
    want = [utf7_encode(x).lower() for x in TRASH_NAMES]
    have = {n.lower(): n for _, n in ok}
    for w in want:
        if w in have:
            return have[w]
    return ""


def quote_box(name):
    return '"%s"' % str(name).replace("\\", "\\\\").replace('"', '\\"')


def _copyuid(M, data=None):
    """COPY / MOVE 后服务器给的 [COPYUID <uidvalidity> <源> <目标>] -> (目标 uidvalidity, 目标 uid) 或 (0, 0)。"""
    blobs = []
    try:
        _, v = M.response("COPYUID")
        blobs += [x for x in (v or []) if x]
    except Exception:
        pass
    for x in data or []:
        if isinstance(x, bytes):
            mm = re.search(rb"\[COPYUID ([^\]]+)\]", x)
            if mm:
                blobs.append(mm.group(1))
    for b in blobs:
        if isinstance(b, str):
            b = b.encode()
        mm = re.match(rb"\s*(\d+)\s+(\d+)\s+(\d+)\s*$", b)
        if mm:
            return int(mm.group(1)), int(mm.group(3))
    return 0, 0

