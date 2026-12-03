"""邮箱发信（2026-12-02）：只由「用户在页面上确认发送」调用（pack.api_draft_send），Agent / 插件没有任何入口。

通道：
- Gmail「用 Google 登录」的账号：smtp.gmail.com:465 SSL + AUTH XOAUTH2，access token 复用 oauth.access_token
  （现有 scope https://mail.google.com/ 已包含发信，不用重新授权）；被拒先强制刷新令牌再试一次，还不行 = reauth。
- IMAP 密码 / 授权码 / 应用专用密码账号：SMTP 用同一个密码。账号可设 smtp_host / smtp_port；不设按服务商预设，
  再不行从 IMAP 主机推断（imap.xxx -> smtp.xxx，465 SSL）。端口 465 = SSL，587 / 25 / 2525 = STARTTLS（强制，不发明文密码）。
- cloud-mail：它的开放 API POST /api/email/send（见 sources/cloudmail.py 的 send）。cloud-mail 自己会存进「已发送」。
发完：Gmail 服务器自动存进「已发送」；其他 IMAP 账号后台尽量 APPEND 到已发送文件夹（\\Sent 特殊用途或常见名字），失败只记日志。
错误一律 SourceError(kind, 中文人话)，不带密码 / 令牌。
附件（2026-12-02 第二版）：发之前 attach.collect 把草稿的附件全部准备好（上传的读文件，原信附件回 IMAP / cloud-mail 取），
任何一个取不到整封不发；有附件时信是 multipart/mixed（正文 text/plain + 各附件），文件名按 RFC 2231
（filename*=utf-8''…，中文名不乱码），Content-Type 按扩展名猜。cloud-mail 把附件转成它接口要的 base64 格式。
"""
import base64
import email
import email.policy
import imaplib
import re
import smtplib
import socket
import ssl
import threading
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from packs.mail.sources import SourceError

TIMEOUT = 30
SMTP_PRESETS = {   # IMAP 预设 -> (SMTP 主机, 端口)
    "gmail": ("smtp.gmail.com", 465),
    "qq": ("smtp.qq.com", 465),
    "163": ("smtp.163.com", 465),
    "126": ("smtp.126.com", 465),
    "exmail": ("smtp.exmail.qq.com", 465),
}
SMTP_BY_IMAP = {   # 常见 IMAP 主机 -> SMTP（名字不是 imap.xxx -> smtp.xxx 规律的）
    "imap.gmail.com": ("smtp.gmail.com", 465),
    "imap.qq.com": ("smtp.qq.com", 465),
    "imap.exmail.qq.com": ("smtp.exmail.qq.com", 465),
    "imap.163.com": ("smtp.163.com", 465),
    "imap.126.com": ("smtp.126.com", 465),
    "imap.yeah.net": ("smtp.yeah.net", 465),
    "outlook.office365.com": ("smtp.office365.com", 587),
    "imap-mail.outlook.com": ("smtp-mail.outlook.com", 587),
    "imap.mail.yahoo.com": ("smtp.mail.yahoo.com", 465),
    "imap.mail.me.com": ("smtp.mail.me.com", 587),
    "imap.aliyun.com": ("smtp.aliyun.com", 465),
    "imap.qiye.aliyun.com": ("smtp.qiye.aliyun.com", 465),
    "imap.sina.com": ("smtp.sina.com", 465),
    "imap.139.com": ("smtp.139.com", 465),
}
STARTTLS_PORTS = (587, 25, 2525)
SENT_NAMES = ("Sent", "Sent Messages", "Sent Items", "Sent Mail", "INBOX.Sent", "INBOX/Sent", "已发送", "已发送邮件",
              "[Gmail]/Sent Mail")
_appenders = []     # 后台 APPEND 线程（测试 join 用）


def _resolve(host, port):
    """测试把真实主机名指到本地假服务器用；正常原样返回。"""
    return host, port


def _ssl_context():
    return ssl.create_default_context()


def security_for(port):
    return "starttls" if int(port) in STARTTLS_PORTS else "ssl"


def smtp_target(acct):
    """IMAP 账号的发信服务器 -> (主机, 端口, ssl|starttls, 怎么来的)。推断不出来 raise SourceError("config")。"""
    if acct.get("auth") == "oauth":
        return "smtp.gmail.com", 465, "ssl", "Gmail"
    host = str(acct.get("smtp_host") or "").strip().lower()
    port = acct.get("smtp_port")
    try:
        port = int(port) if port not in (None, "", 0) else 0
    except (TypeError, ValueError):
        port = 0
    how = "账号设置"
    if not host:
        imap_host = str(acct.get("host") or "").strip().lower()
        if acct.get("preset") in SMTP_PRESETS:
            host, p0 = SMTP_PRESETS[acct["preset"]]
            how = "服务商预设"
        elif imap_host in SMTP_BY_IMAP:
            host, p0 = SMTP_BY_IMAP[imap_host]
            how = "常见服务商"
        elif imap_host.startswith("imap.") and imap_host.count(".") >= 2:
            host, p0 = "smtp." + imap_host[5:], 465
            how = "按收信服务器推断"
        else:
            raise SourceError("config", "推断不出发信（SMTP）服务器：请在账号「编辑」里填发信服务器和端口")
        port = port or p0
    port = port or 465
    return host, port, security_for(port), how


def describe(acct):
    """账号卡片 / 发送确认里显示的发信方式；不能发的给原因。返回 {can_send, label, note}。"""
    if acct.get("kind") == "cloudmail":
        return {"can_send": True, "label": "cloud-mail 接口发信", "note": "要 cloud-mail 管理员开着发件功能（并配了 Resend / Cloudflare 发信）"}
    if acct.get("kind") != "imap":
        return {"can_send": False, "label": "", "note": "这类账号不支持发信"}
    try:
        h, p, sec, how = smtp_target(acct)
    except SourceError as e:
        return {"can_send": False, "label": "", "note": e.msg}
    return {"can_send": True, "label": "%s:%d %s" % (h, p, "SSL" if sec == "ssl" else "STARTTLS"), "note": how}


# ---------------------------------------------------------------- 组信
# 信的 policy：行宽放到 200（RFC 5322 上限 998）。默认 78 时 email 库折叠「长 MIME 类型 + 非 ASCII 的 name 参数」的
# Content-Type 会把类型本身编成 =?utf-8?q?…?=（xlsx 这类长类型就坏了）；200 时类型留在第一行，RFC 2231 分段照常。
MSG_POLICY = email.policy.default.clone(max_line_length=200)


def _att_headers_ok(part, name, ctype):
    """自检：这个附件的信头按要发的样子折叠后再解析，文件名和类型都还原得回来。"""
    try:
        raw = b"".join(MSG_POLICY.fold_binary(k, v) for k, v in part.items()) + b"\n"
        p = email.message_from_bytes(raw, policy=email.policy.default)
        return p.get_filename() == name and p.get_content_type() == ctype
    except Exception:
        return False


def add_attachments(msg, files):
    """files = [(文件名, mime, bytes)] -> 挂到 msg 上（msg 变成 multipart/mixed）。
    文件名：Content-Disposition 的 filename 和 Content-Type 的 name（老客户端认这个）都用 RFC 2231（filename*=utf-8''…，
    长名字自动分段 filename*0*= / *1*=）。自检不过（个别 Python 版本折叠有毛病）就退回只带 filename，再不过换成
    application/octet-stream；还不过报错，不发一封附件名乱码的信。"""
    for name, ctype, data in files or []:
        ctype = (ctype or "application/octet-stream").lower()
        maintype, _, subtype = ctype.partition("/")
        if not maintype or not subtype:
            maintype, subtype, ctype = "application", "octet-stream", "application/octet-stream"
        tries = [(maintype, subtype, {"name": name}), (maintype, subtype, None), ("application", "octet-stream", None)]
        for mt, st, params in tries:
            kw = {"params": params} if params else {}
            msg.add_attachment(data, maintype=mt, subtype=st, filename=name, **kw)
            part = msg.get_payload()[-1]
            if _att_headers_ok(part, name, "%s/%s" % (mt, st)):
                break
            msg.get_payload().pop()
        else:
            raise SourceError("config", "附件名「%s」编码不了，请改个名字再试" % name[:60])
    return msg


def build_message(draft, from_addr, files=None):
    """草稿 -> EmailMessage（正文纯文本 UTF-8；有附件时 multipart/mixed）。返回 (msg, 收件人地址列表)。"""
    msg = EmailMessage(policy=MSG_POLICY)
    msg["From"] = from_addr
    to = [r for r in draft.get("to") or [] if r.get("addr")]
    cc = [r for r in draft.get("cc") or [] if r.get("addr")]
    if not to:
        raise SourceError("config", "还没填收件人")
    msg["To"] = ", ".join(formataddr((r.get("name") or "", r["addr"])) for r in to)
    if cc:
        msg["Cc"] = ", ".join(formataddr((r.get("name") or "", r["addr"])) for r in cc)
    msg["Subject"] = draft.get("subject") or "（无主题）"
    msg["Date"] = formatdate(localtime=True)
    dom = from_addr.rsplit("@", 1)[-1] if "@" in from_addr else None
    msg["Message-ID"] = make_msgid(domain=dom)
    if draft.get("in_reply_to"):
        msg["In-Reply-To"] = draft["in_reply_to"]
        msg["References"] = draft.get("references") or draft["in_reply_to"]
    msg["User-Agent"] = "workbench-mail"
    msg.set_content(draft.get("text") or "", charset="utf-8")
    if files:
        add_attachments(msg, files)
    rcpts = []
    seen = set()
    for r in to + cc:
        k = r["addr"].lower()
        if k not in seen:
            seen.add(k)
            rcpts.append(r["addr"])
    return msg, rcpts


# ---------------------------------------------------------------- SMTP
def _auth_hint(acct, raw):
    p = acct.get("preset")
    if p == "gmail":
        return "Gmail 发信认证失败：确认填的是「应用专用密码」（不是 Google 密码）；收信正常的话一般是密码刚改过"
    if p in ("qq", "163", "126"):
        return "发信认证失败：确认网页版已开启「SMTP 服务」，并填的是「授权码」不是登录密码"
    if p == "exmail":
        return "腾讯企业邮发信认证失败：开了微信安全登录要用「客户端专用密码」，管理员也要允许 SMTP"
    return "发信认证失败：发信服务器不认这个账号 / 密码（有的服务商发信要单独开 SMTP 或用专用密码）%s" % (
        "（服务器说：%s）" % raw if raw else "")


def _server_text(e):
    try:
        t = e.smtp_error
        t = t.decode("utf-8", "replace") if isinstance(t, bytes) else str(t)
    except Exception:
        t = str(e)
    return re.sub(r"\s+", " ", t)[:120]


def _is_timeout(e):
    return isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in str(e).lower()


def _connect(host, port, sec):
    h, p = _resolve(host, port)
    try:
        if sec == "ssl":
            s = smtplib.SMTP_SSL(h, p, timeout=TIMEOUT, context=_ssl_context())
        else:
            s = smtplib.SMTP(h, p, timeout=TIMEOUT)
            s.ehlo()
            if not s.has_extn("starttls"):
                s.close()
                raise SourceError("config", "%s:%d 不支持 STARTTLS 加密，为了不明文发送密码不连了（换 465 端口 SSL 试试）" % (host, port))
            s.starttls(context=_ssl_context())
        s.ehlo()
        return s
    except SourceError:
        raise
    except (socket.timeout, TimeoutError):
        raise SourceError("timeout", "连接发信服务器 %s:%d 超时（服务器出网是否放行了这个端口？）" % (host, port))
    except ssl.SSLCertVerificationError:
        raise SourceError("network", "发信服务器证书校验失败（%s）" % host)
    except ssl.SSLError as e:
        raise SourceError("network", "和发信服务器的加密连接失败：%s（465 用 SSL、587 用 STARTTLS）" % str(e)[:80])
    except socket.gaierror:
        raise SourceError("network", "找不到发信服务器 %s（地址写错了，或服务器 DNS 不通）" % host)
    except smtplib.SMTPException as e:
        if _is_timeout(e):   # 等欢迎语超时：smtplib 包成了 SMTPServerDisconnected
            raise SourceError("timeout", "连接发信服务器 %s:%d 超时（服务器没有响应）" % (host, port))
        raise SourceError("protocol", "发信服务器 %s 握手失败：%s" % (host, _server_text(e)))
    except OSError as e:
        raise SourceError("network", "连不上发信服务器 %s:%d（%s）" % (host, port, (getattr(e, "strerror", "") or str(e))[:60]))


def _login_password(s, acct, user, pw):
    try:
        try:
            s.login(user, pw)
        except UnicodeEncodeError:   # 非 ASCII 密码：AUTH PLAIN（UTF-8）
            blob = base64.b64encode(("\0%s\0%s" % (user, pw)).encode("utf-8")).decode("ascii")
            code, resp = s.docmd("AUTH", "PLAIN " + blob)
            if code != 235:
                raise smtplib.SMTPAuthenticationError(code, resp)
    except smtplib.SMTPAuthenticationError as e:
        raise SourceError("auth", _auth_hint(acct, _server_text(e)))
    except smtplib.SMTPNotSupportedError:
        raise SourceError("config", "发信服务器不支持密码登录（AUTH）")


def _login_xoauth2(s, user, token):
    """AUTH XOAUTH2 <base64>：成功 235；失败时 Gmail 先回 334 + base64 错误详情，按 RFC 7628 回一个空行再拿 535。
    不用 smtplib.auth：Python 3.9 里它把回空行编码成 bytes，putcmd 会 TypeError。"""
    from packs.mail import oauth
    s.ehlo_or_helo_if_needed()
    blob = base64.b64encode(oauth.xoauth2(user, token).encode("utf-8")).decode("ascii")
    code, resp = s.docmd("AUTH", "XOAUTH2 " + blob)
    if code == 334:
        code, resp = s.docmd("")
    if code not in (235, 503):
        raise smtplib.SMTPAuthenticationError(code, resp)


def _send_smtp(acct, secret, draft, files=None):
    host, port, sec, _ = smtp_target(acct)
    user = str(acct.get("user") or "").strip()
    msg, rcpts = build_message(draft, user, files)
    oauth_acct = acct.get("auth") == "oauth"
    for attempt in (0, 1):
        s = _connect(host, port, sec)
        try:
            if oauth_acct:
                from packs.mail import oauth
                token = oauth.access_token(acct["id"], force=bool(attempt))   # reauth / network 直接往外抛
                try:
                    _login_xoauth2(s, user, token)
                except smtplib.SMTPAuthenticationError as e:
                    oauth.forget(acct["id"])
                    if attempt:
                        print("[mail] 账号 %s SMTP XOAUTH2 被拒：%s" % (acct["id"], _server_text(e)[:80]), flush=True)
                        raise SourceError("reauth", "Gmail 拒绝了 Google 登录的令牌（授权可能被撤销），请到「账号」点「重新登录」后再发")
                    continue   # 令牌可能刚过期：强制刷新后重连再试一次
            else:
                pw = secret.replace(" ", "") if acct.get("preset") == "gmail" else secret
                if not pw:
                    raise SourceError("config", "这个账号没存密码 / 授权码，发不了信：先在「账号 → 编辑」里填上")
                _login_password(s, acct, user, pw)
            try:
                refused = s.send_message(msg, from_addr=user, to_addrs=rcpts)
            except smtplib.SMTPRecipientsRefused as e:
                bad = ", ".join(list(e.recipients)[:5])
                raise SourceError("protocol", "收件人全部被服务器拒收（%s）：检查地址是否写错" % bad)
            except smtplib.SMTPSenderRefused as e:
                raise SourceError("protocol", "发信服务器不让用 %s 发信：%s" % (user, _server_text(e)))
            except smtplib.SMTPDataError as e:
                raise SourceError("protocol", "发信服务器拒收了这封信（%d）：%s" % (e.smtp_code, _server_text(e)))
            if refused:
                print("[mail] 账号 %s 有 %d 个收件人被拒" % (acct["id"], len(refused)), flush=True)
            return msg, sorted(refused or {})
        except SourceError:
            raise
        except (socket.timeout, TimeoutError):
            raise SourceError("timeout", "发信服务器 %s 响应超时：信可能没发出去，请到「已发送」核对后再重试" % host)
        except smtplib.SMTPServerDisconnected as e:
            if _is_timeout(e):
                raise SourceError("timeout", "发信服务器 %s 响应超时：信可能没发出去，请到「已发送」核对后再重试" % host)
            raise SourceError("network", "发信服务器 %s 中途断开了连接：信可能没发出去，请到「已发送」核对后再重试" % host)
        except smtplib.SMTPException as e:
            raise SourceError("protocol", "发信失败：%s" % _server_text(e))
        except OSError as e:
            raise SourceError("network", "发信时连接断开（%s）" % str(e)[:60])
        finally:
            try:
                s.quit()
            except Exception:
                try:
                    s.close()
                except Exception:
                    pass
    raise SourceError("reauth", "Gmail 拒绝了 Google 登录的令牌，请到「账号」点「重新登录」后再发")


# ---------------------------------------------------------------- 已发送（IMAP APPEND）
def imap_utf7(s):
    """文件夹名 -> IMAP 修改版 UTF-7（RFC 3501 5.1.3），比较「已发送」这类中文名用。"""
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


def _pick_sent(lines):
    """LIST 结果 -> 已发送文件夹（原样，已编码的名字）。先认 \\Sent 特殊用途，再认常见名字。"""
    folders = []
    for ln in lines or []:
        if isinstance(ln, tuple):
            ln = ln[0]
        if not isinstance(ln, bytes):
            continue
        m = re.match(rb'\((?P<f>[^)]*)\)\s+(?:"(?:[^"\\]|\\.)*"|NIL)\s+(?P<n>.+)$', ln.strip())
        if not m:
            continue
        name = m.group("n").decode("utf-8", "replace").strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        folders.append((m.group("f").decode("ascii", "replace"), name))
    for flags, name in folders:
        if "\\sent" in flags.lower():
            return name
    want = {imap_utf7(n).lower(): n for n in SENT_NAMES}
    for _, name in folders:
        if name.lower() in want:
            return name
    return ""


def append_sent(acct, secret, raw):
    """把发出去的信存进 IMAP 账号的「已发送」：找不到文件夹 / 出错只记日志，返回 (ok, 说明)。"""
    from packs.mail.sources import imap as imap_src
    src = imap_src.ImapSource(acct, secret)
    try:
        M = src.connect()
        typ, lines = M.list()
        if typ != "OK":
            return False, "列不出文件夹"
        box = _pick_sent(lines)
        if not box:
            return False, "没找到「已发送」文件夹"
        quoted = '"%s"' % box.replace("\\", "\\\\").replace('"', '\\"')
        typ, _ = M.append(quoted, "(\\Seen)", imaplib.Time2Internaldate(time.time()), raw)
        return (typ == "OK"), ("已存进 %s" % box if typ == "OK" else "服务器拒绝 APPEND")
    except SourceError as e:
        return False, e.msg
    except Exception as e:
        return False, "%s" % type(e).__name__
    finally:
        src.close()


def _append_async(acct, secret, raw):
    def run():
        ok, why = append_sent(acct, secret, raw)
        if not ok:
            print("[mail] 账号 %s 存「已发送」没成功（信已发出）：%s" % (acct.get("id"), why), flush=True)
    t = threading.Thread(target=run, daemon=True, name="mail-append-sent")
    t.start()
    _appenders[:] = _appenders[-4:] + [t]
    return t


# ---------------------------------------------------------------- 入口
def send(acct, secret, draft):
    """发一封草稿。成功返回 {"message_id", "refused": [被拒的收件人], "sent_copy": "gmail|append|cloudmail"}；失败 raise SourceError。"""
    kind = acct.get("kind")
    if kind not in ("cloudmail", "imap"):
        raise SourceError("unsupported", "这类账号不支持发信")
    from packs.mail import attach
    if kind == "cloudmail" and len(draft.get("atts") or []) > attach.CM_N_MAX:
        raise SourceError("unsupported", "cloud-mail 一封最多带 %d 个附件（它自己的限制），现在有 %d 个：去掉一些，或换别的账号发"
                          % (attach.CM_N_MAX, len(draft.get("atts") or [])))
    files = attach.collect(draft)   # 取不到 / 超限 raise，这时还没连发信服务器
    if kind == "cloudmail":
        from packs.mail.sources import make
        src = make(acct, secret)
        try:
            out = src.send(draft, files)
        finally:
            src.close()
        return {"message_id": "", "refused": [], "sent_copy": "cloudmail", "info": out}
    msg, refused = _send_smtp(acct, secret, draft, files)
    gmail = acct.get("auth") == "oauth" or str(acct.get("host") or "").lower() == "imap.gmail.com" or \
        smtp_target(acct)[0] == "smtp.gmail.com"
    copy = "gmail"
    if not gmail:
        copy = "append"
        try:
            _append_async(acct, secret, msg.as_bytes())
        except Exception as e:
            print("[mail] 存「已发送」没起来：%s" % type(e).__name__, flush=True)
    return {"message_id": str(msg["Message-ID"] or ""), "refused": refused, "sent_copy": copy}
