"""实时收信（2026-12-14，用户定）：有推送就马上走现有的增量同步 + 验证码推送，轮询保留作兜底。

- cloud-mail（maillab/cloud-mail 3.6 起自带，照源码 mail-worker/src/websocket/connect.js、hub.js、auth.js、notify.js，
  mail-vue/src/websocket/client.js 查过）：
    wss://<cloud-mail 域名>/realtime?token=<登录令牌>[&scope=all-email]
  令牌就是 /api/login 拿到的那个（和同步共用内存里的令牌，不额外登录）；scope 不写 = 登录用户自己的收件箱 hub，
  all-email = 全站「全部邮件」hub（要管理员 / all-email:query，和 /api/allEmail/list 同一个权限）。不发 Origin（它只在有
  Origin 时校验同域）。鉴权失败它照样 101 握手成功，然后发 {"type":"error","code":401} 并用 4401 关闭。
  推送：{"type":"new_message","emailId","accountId","userId"}（只是通知，不带正文）。心跳：客户端发 {"type":"ping"} 回 "pong"。
  hub 是 Durable Object（Hibernation WebSocket，空闲时休眠，出站推送不计请求）。所以：
    · 账号实际模式 cm_mode = all 订阅 all-email，其余订阅自己的收件箱；one 模式只认 accountId 等于收取地址的推送。
    · 连上后先发一个 ping，收到 pong 才算连上（区分「鉴权失败的假握手」）；之后每 PING_EVERY 秒一个 ping（每条入站消息
      计 1/20 个 DO 请求，一天约一百个）；DEAD_AFTER 秒什么都没收到 = 连接死了，重连。
    · 收到推送 -> sync.wake(账号)：马上跑一次快速同步（/api/email/latest 或 /api/allEmail/latest，只拿新信），
      走原来的写库、mail.received 事件和验证码推送；连续几封合并（WAKE_DEBOUNCE 秒防抖 + 同步中再来就跑完再补一次）。
    · 连着的时候轮询放慢到 CM_LIVE_INTERVAL 秒（sync.interval_s 看 live()）：原来 15 秒一次，一天 5760 个 Worker 请求，
      现在约 480 个 + 心跳；断线马上补拉一次，恢复原来的 15 秒轮询，按 2、4、8…秒退避（最多 BACKOFF_MAX，带抖动）重连。
    · 4401：先丢掉令牌重新登录再连一次，还不行就轮询兜底，RETRY_AUTH 秒后再试；握手不是 101（老版本没有 /realtime 是 404、
      没绑 Durable Object 是 503、/realtime 没走 Worker 会回网页 200）= 不支持，RETRY_UNSUPPORTED 秒后再试。
- IMAP（Gmail 及通用 IMAP，RFC 2177 IDLE）：每账号一条长连接，复用适配器的登录（应用专用密码 / 授权码 / XOAUTH2，
  令牌由 oauth.access_token 刷新），EXAMINE INBOX（只读）后 IDLE；收到 EXISTS / EXPUNGE / FETCH -> sync.wake。
    · 每 IDLE_RENEW 秒（25 分钟，Gmail 29 分钟会断）DONE 再重新 IDLE；DONE 后 30 秒没回 OK = 连接死了，重连。
    · Google 登录的账号连接满 OAUTH_RECONNECT 秒（令牌 1 小时过期）在续 IDLE 的时候顺手重连（重连时刷新令牌）。
    · 登录后 CAPABILITY 没有 IDLE = 服务器不支持，轮询兜底，RETRY_UNSUPPORTED 秒后再看；IDLE 被拒同样处理。
    · 连着的时候轮询放慢到至少 IMAP_LIVE_INTERVAL 秒；断线退避重连；每次连上（含重连）补拉一次。
    · 认证失败 RETRY_AUTH 秒后再试（同步那边连续失败会暂停账号，暂停的账号不起实时连接）；令牌失效（reauth）等用户重新登录。
- 生命周期：sync 的快速调度线程每 FAST_TICK 秒 reconcile()：按账号配置算一个签名（服务器、用户、密码 / 令牌指纹、
  cloud-mail 的订阅范围），没有的起、变了的重起、删了 / 停用 / 暂停的停；包停用（refresh 心跳断了或插件页关了）stop_all()。
  每个连接一个后台线程，停的时候设标志并直接掐断 socket，线程退出前关连接；账号之间互不影响。
- 状态只在内存（public() 给设置页：已连接 / 连接中 / 轮询兜底 + 原因）；日志只在状态变化时打一行，不打令牌、密码、URL。
"""
import hashlib
import json
import random
import re
import socket
import ssl
import threading
import time
import urllib.parse

from packs.mail import store

ENABLED = True               # 测试夹具关掉，免得别的用例起后台连接
CM_LIVE_INTERVAL = 180       # cloud-mail 实时连着时的兜底轮询（秒）
IMAP_LIVE_INTERVAL = 900     # IMAP IDLE 连着时的兜底轮询下限（秒）
PING_EVERY = 45
PONG_WAIT = 10
DEAD_AFTER = 130
IDLE_RENEW = 25 * 60
IDLE_REPLY = 30
OAUTH_RECONNECT = 50 * 60
BACKOFF_MIN = 2
BACKOFF_MAX = 300
STABLE_AFTER = 60            # 连上超过这么久再断，退避从头算
RETRY_AUTH = 1800
RETRY_UNSUPPORTED = 6 * 3600
WAKE_DEBOUNCE = 1.0
TICK = 1.0
STOP_GRACE = 3.0
UA = "workbench-mail/1.0"

_lock = threading.Lock()
_listeners = {}              # 账号 id -> _Listener
_status = {}                 # 账号 id -> {"state", "via", "note", "since", "last_event"}

LABELS = {"live": "实时推送已连接", "connecting": "实时连接中", "fallback": "轮询兜底", "off": ""}


class _Retry(Exception):
    """这次连不了，wait 秒后再试（None = 按退避）；note 给设置页看。"""

    def __init__(self, note, wait=None):
        Exception.__init__(self, note)
        self.note = note
        self.wait = wait


# ---------------------------------------------------------------- 对外
def status(aid):
    with _lock:
        return dict(_status.get(aid) or {"state": "off"})


def live(aid):
    with _lock:
        return (_status.get(aid) or {}).get("state") == "live"


def live_interval(acct):
    """sync.interval_s 用：实时连着时兜底轮询至少多少秒；没连着 0。"""
    if not acct or not live(acct.get("id")):
        return 0
    return CM_LIVE_INTERVAL if acct.get("kind") == "cloudmail" else IMAP_LIVE_INTERVAL


def public(acct):
    st = status(acct.get("id"))
    state = st.get("state") or "off"
    via = "websocket" if acct.get("kind") == "cloudmail" else "idle"
    return {"state": state, "via": via, "label": LABELS.get(state, ""), "note": str(st.get("note") or "")[:200],
            "since": int(st.get("since") or 0), "last_event": int(st.get("last_event") or 0)}


def _set(aid, state, note="", event=False):
    """改状态；状态变了返回 True。"""
    with _lock:
        cur = _status.get(aid) or {}
        changed = cur.get("state") != state
        new = dict(cur, state=state, note=note)
        if changed:
            new["since"] = int(time.time())
        if event:
            new["last_event"] = int(time.time())
        _status[aid] = new
    return changed


def _fp(s):
    return hashlib.sha256(("wb-rt|" + (s or "")).encode("utf-8")).hexdigest()[:16]


def signature(acct):
    """这个账号要不要实时连接、按什么配置连：返回可比较的元组；None = 不连（停用 / 暂停 / 还没同步过 / 没密码）。"""
    aid = acct.get("id")
    if not aid or not acct.get("enabled", True):
        return None
    st = store.get_state(aid)
    if (st.get("_sync") or {}).get("paused"):
        return None
    kind = acct.get("kind")
    if kind == "cloudmail":
        secret = store.get_secret(aid)
        mode = st.get("cm_mode")
        if not secret or mode not in ("one", "user", "all"):
            return None   # 第一次同步定下实际模式之后再连
        scope = "all-email" if mode == "all" else "inbox"
        acc = int(st.get("cm_account") or 0) if mode == "one" else 0
        return ("cm", str(acct.get("base") or ""), str(acct.get("user") or ""), _fp(secret), scope, acc)
    if kind == "imap":
        if acct.get("auth") == "oauth":
            cred = store.get_oauth(aid).get("refresh_token") or ""
        else:
            cred = store.get_secret(aid)
        if not cred:
            return None
        return ("imap", str(acct.get("host") or ""), int(acct.get("port") or 0), str(acct.get("security") or ""),
                str(acct.get("user") or ""), str(acct.get("preset") or ""), str(acct.get("auth") or ""), _fp(cred))
    return None


def reconcile():
    """按当前账号配置起 / 停 / 重起连接。返回 {"started": [...], "stopped": [...]}。"""
    if not ENABLED:
        stop_all()
        return {"started": [], "stopped": []}
    want = {}
    for a in store.accounts():
        try:
            sig = signature(a)
        except Exception as e:
            print("[mail] 实时连接配置读取出错：%r" % (e,), flush=True)
            sig = None
        if sig:
            want[a["id"]] = (a, sig)
    started, stopped, old = [], [], []
    with _lock:
        for aid, lis in list(_listeners.items()):
            w = want.get(aid)
            if w is None or w[1] != lis.sig or not lis.is_alive():
                old.append(_listeners.pop(aid))
                if w is None:
                    _status.pop(aid, None)
                stopped.append(aid)
        for aid, (a, sig) in want.items():
            if aid in _listeners:
                continue
            lis = _Listener(a, sig)
            _listeners[aid] = lis
            _status[aid] = {"state": "connecting", "note": "", "since": int(time.time())}
            started.append(aid)
    for lis in old:
        lis.stop()
    for aid in started:
        with _lock:
            lis = _listeners.get(aid)
        if lis is not None:
            lis.start()
    return {"started": started, "stopped": [a for a in stopped if a not in started]}


def stop(aid):
    with _lock:
        lis = _listeners.pop(aid, None)
        _status.pop(aid, None)
    if lis is not None:
        lis.stop()
    return lis is not None


def stop_all():
    with _lock:
        old = list(_listeners.values())
        _listeners.clear()
        _status.clear()
    for lis in old:
        lis.stop()
    return len(old)


def active():
    """当前在跑的连接（测试 / 排查用）。"""
    with _lock:
        return {aid: lis for aid, lis in _listeners.items()}


def _wake(aid):
    from packs.mail import sync
    try:
        sync.wake(aid)
    except Exception as e:
        print("[mail] 账号 %s 实时触发同步出错：%r" % (aid, e), flush=True)


# ---------------------------------------------------------------- 每个账号一个线程
class _Listener(threading.Thread):
    def __init__(self, acct, sig):
        threading.Thread.__init__(self, daemon=True, name="mail-rt-" + acct["id"])
        self.aid = acct["id"]
        self.acct = dict(acct)
        self.sig = sig
        self.ev = threading.Event()
        self._conn = None
        self._pend = 0.0
        self.was_live = False

    def stop(self):
        """叫停：线程每 TICK 秒看一次标志，自己体面关连接（WebSocket close / IMAP DONE + LOGOUT）；
        STOP_GRACE 秒后还没退（卡在建连 / 握手里）就直接掐断 socket。"""
        self.ev.set()
        t = threading.Timer(STOP_GRACE, self._force)
        t.daemon = True
        t.start()

    def _force(self):
        if not self.is_alive():
            return
        c = self._conn
        if c is not None:
            try:
                c.abort(close=False)   # 只 shutdown：卡住的线程马上返回，自己关 socket
            except Exception:
                pass

    def stopped(self):
        return self.ev.is_set()

    def _mine(self):
        with _lock:
            return _listeners.get(self.aid) is self

    def _state(self, state, note=""):
        if not self._mine():
            return False
        return _set(self.aid, state, note)

    def _event(self):
        if self._mine():
            with _lock:
                cur = _status.get(self.aid)
                if cur is not None:
                    cur["last_event"] = int(time.time())
        if not self._pend:
            self._pend = time.time()

    def _flush_wake(self, force=False):
        if self._pend and (force or time.time() - self._pend >= WAKE_DEBOUNCE):
            self._pend = 0.0
            if not self.stopped() and self._mine():
                _wake(self.aid)

    def _went_live(self, note=""):
        """连上了：标 live，补拉一次（断线 / 启动期间可能漏了）。"""
        if self._state("live", note):
            print("[mail] 账号 %s 实时推送已连接（%s）" % (self.aid, "cloud-mail WebSocket" if self.sig[0] == "cm" else "IMAP IDLE"),
                  flush=True)
        self.was_live = True
        if not self.stopped() and self._mine():
            _wake(self.aid)

    def run(self):
        fails = 0
        try:
            while not self.stopped():
                t0 = time.time()
                wait = None
                note = ""
                try:
                    if self.sig[0] == "cm":
                        self._cm_session()
                    else:
                        self._imap_session()
                    if self.stopped():
                        break
                    fails = 0
                    continue          # 计划内重连（续令牌）：马上再连
                except _Retry as r:
                    wait, note = r.wait, r.note
                except Exception as e:   # 兜底：别让线程死掉
                    if self.stopped():
                        break
                    note = "实时连接出错（详情在服务器日志）"
                    print("[mail] 账号 %s 实时连接出错：%r" % (self.aid, e), flush=True)
                finally:
                    self._conn = None
                    self._flush_wake(force=True)
                if self.stopped():
                    break
                if time.time() - t0 > STABLE_AFTER:
                    fails = 0
                fails += 1
                if wait is None:
                    wait = min(BACKOFF_MAX, BACKOFF_MIN * (2 ** (fails - 1)))
                    wait = wait * (0.8 + 0.4 * random.random())
                changed = self._state("fallback", note or "实时连接断开，%d 秒后重连" % int(wait))
                if changed:
                    print("[mail] 账号 %s 实时推送不可用，改用轮询兜底：%s" % (self.aid, note or "连接断开"), flush=True)
                if self.was_live:
                    self.was_live = False
                    if self._mine():
                        _wake(self.aid)   # 断线：马上补拉一次，之后恢复原来的轮询间隔
                self.ev.wait(wait)
        finally:
            c, self._conn = self._conn, None
            if c is not None:
                try:
                    c.abort()
                except Exception:
                    pass

    # ------------------------------------------------------------ cloud-mail WebSocket
    def _cm_session(self):
        from packs.mail import wsclient
        from packs.mail.sources import SourceError
        from packs.mail.sources import cloudmail as cm
        secret = store.get_secret(self.aid)
        src = cm.CloudMailSource(self.acct, secret)
        scope, acc = self.sig[4], self.sig[5]
        for attempt in (0, 1):
            try:
                tok = src._login() if attempt else src._token()
            except SourceError as e:
                if e.kind in ("auth", "config", "reauth"):
                    raise _Retry("cloud-mail 登录失败，实时推送暂停：%s" % e.msg, RETRY_AUTH)
                raise _Retry("连不上 cloud-mail：%s" % e.msg)
            url = ws_url(src.base, tok, scope)
            if not url:
                raise _Retry("cloud-mail 地址不对", RETRY_AUTH)
            try:
                ws = wsclient.WebSocket.connect(url, headers={"User-Agent": UA, "Cache-Control": "no-cache"}, timeout=15)
            except wsclient.HandshakeError as e:
                raise _Retry("这个 cloud-mail 没开实时推送（握手返回 HTTP %s，可能版本低于 3.6 或没绑 Durable Object），用轮询"
                             % e.status, RETRY_UNSUPPORTED)
            except wsclient.WSError as e:
                raise _Retry("实时连接失败：%s" % str(e)[:80])
            self._conn = ws
            if self.stopped():
                ws.abort()
                return
            try:
                ok = self._cm_hello(ws)
            except wsclient.WSError as e:
                ws.abort()
                raise _Retry("实时连接失败：%s" % str(e)[:80])
            if ok:
                break
            ws.abort()
            self._conn = None
            cm.forget_token(self.aid)   # 令牌被 cloud-mail 作废了：重新登录再试一次（同步也会用新令牌）
            if attempt:
                why = "这个账号没有「全部邮件」的实时推送权限" if scope == "all-email" else "cloud-mail 拒绝了实时连接（4401）"
                raise _Retry(why + "，用轮询兜底", RETRY_AUTH)
        try:
            self._went_live()
            last_ping = time.time()
            while not self.stopped():
                msg = ws.recv(timeout=TICK)
                now = time.time()
                if msg is not None:
                    self._cm_message(msg, acc)
                self._flush_wake()
                if now - last_ping >= PING_EVERY:
                    ws.send_text('{"type":"ping"}')
                    last_ping = now
                if now - ws.last_rx > DEAD_AFTER:
                    raise _Retry("实时连接 %d 秒没有回应，重连" % DEAD_AFTER)
        except wsclient.Closed as e:
            if self.stopped():
                return
            if e.code == 4401:
                cm.forget_token(self.aid)
                raise _Retry("cloud-mail 令牌失效，重新登录后重连")
            raise _Retry("实时连接被关闭（%s），重连" % e.code)
        except wsclient.WSError as e:
            if self.stopped():
                return
            raise _Retry("实时连接断开（%s），重连" % str(e)[:60])
        finally:
            if self.stopped():
                ws.close(1000, "bye", wait=0.5)
            else:
                ws.abort()

    def _cm_hello(self, ws):
        """连上后先 ping：收到 pong（或任何正常消息）= 连上了；收到 error / 4401 关闭 = 鉴权失败（返回 False）。"""
        from packs.mail import wsclient
        ws.send_text('{"type":"ping"}')
        end = time.time() + PONG_WAIT
        while time.time() < end and not self.stopped():
            try:
                msg = ws.recv(timeout=min(TICK, max(0.05, end - time.time())))
            except wsclient.Closed as e:
                if e.code == 4401:
                    return False
                raise
            if msg is None:
                continue
            kind, data = msg
            if kind == "text" and data.strip() == "pong":
                return True
            p = _json(data) if kind == "text" else None
            if isinstance(p, dict) and p.get("type") == "error":
                return False
            if isinstance(p, dict) and p.get("type") == "new_message":
                self._event()
                return True
        if self.stopped():
            return True
        raise wsclient.WSError("连上后 %d 秒没回 pong" % PONG_WAIT)

    def _cm_message(self, msg, acc):
        kind, data = msg
        if kind != "text" or data.strip() == "pong":
            return
        p = _json(data)
        if not isinstance(p, dict):
            return
        if p.get("type") == "error":
            raise _Retry("cloud-mail 拒绝了实时连接", RETRY_AUTH)
        if p.get("type") != "new_message":
            return
        if acc:
            try:
                if int(p.get("accountId") or 0) != acc:
                    return   # 只收一个地址：别的地址的信不管
            except (TypeError, ValueError):
                pass
        self._event()

    # ------------------------------------------------------------ IMAP IDLE
    def _imap_session(self):
        import imaplib
        from packs.mail.sources import SourceError
        from packs.mail.sources import imap as im
        secret = store.get_secret(self.aid)
        src = im.ImapSource(self.acct, secret)
        conn = None
        try:
            try:
                M = src.connect()
            except SourceError as e:
                if e.kind == "reauth":
                    raise _Retry("Google 登录已失效，等重新登录", RETRY_UNSUPPORTED)
                if e.kind in ("auth", "config"):
                    raise _Retry("登录失败，实时推送暂停：%s" % e.msg, RETRY_AUTH)
                raise _Retry("连不上邮箱服务器：%s" % e.msg)
            if self.stopped():
                return
            caps = set()
            try:
                typ, dat = M.capability()
                for d in dat or []:
                    if isinstance(d, bytes):
                        caps |= {c.upper() for c in d.decode("ascii", "replace").split()}
            except Exception:
                caps = {str(c).upper() for c in (getattr(M, "capabilities", ()) or ())}
            if "IDLE" not in caps:
                raise _Retry("这个邮箱服务器不支持 IMAP IDLE，用轮询", RETRY_UNSUPPORTED)
            try:
                typ, dat = M.select("INBOX", readonly=True)
                if typ != "OK":
                    raise _Retry("打不开收件箱")
            except (imaplib.IMAP4.error, ValueError, TypeError) as e:
                raise _Retry("打不开收件箱：%s" % str(e)[:60])
            except OSError as e:
                raise _Retry("连接断开（%s）" % str(e)[:60])
            sock = getattr(M, "sock", None)
            if sock is None:
                raise _Retry("这个连接不支持 IDLE，用轮询", RETRY_UNSUPPORTED)
            conn = _Idle(sock, _drain(M))
            try:
                M.file.close()   # imaplib 的读缓冲已经取空；不关它 socket.close() 不会真正释放连接
            except Exception:
                pass
            src.M = None   # 之后自己管这条连接
            self._conn = conn
            if self.stopped():
                return
            t_conn = time.time()
            first = True
            while not self.stopped():
                try:
                    conn.idle()
                except _IdleRefused:
                    raise _Retry("服务器拒绝了 IDLE，用轮询", RETRY_UNSUPPORTED)
                if first:
                    first = False
                    self._went_live()   # 连上就补拉一次（断线 / 重连期间可能漏了）
                renew = time.time() + IDLE_RENEW
                while not self.stopped() and time.time() < renew:
                    line = conn.read_line(TICK)
                    if line is not None:
                        m = re.match(rb"\*\s+(\d+)\s+(EXISTS|EXPUNGE|FETCH)\b", line, re.I)
                        if m:
                            self._event()
                        elif re.match(rb"\*\s+BYE\b", line, re.I):
                            raise _Retry("服务器断开了 IDLE 连接，重连")
                    self._flush_wake()
                if self.stopped():
                    break
                conn.done()
                if src.oauth and time.time() - t_conn > OAUTH_RECONNECT:
                    break          # 令牌快过期：重连时刷新
        except _IdleDead as e:
            if self.stopped():
                return
            raise _Retry("IDLE 连接断开（%s），重连" % str(e)[:60])
        finally:
            if conn is not None:
                if self.stopped():
                    conn.logout()
                conn.abort()
            try:
                src.close()
            except Exception:
                pass


class _IdleDead(Exception):
    pass


class _IdleRefused(Exception):
    pass


def _drain(M):
    """把 imaplib 缓冲里没读的字节取出来（之后直接读 socket）。没有就返回 b""。"""
    f = getattr(M, "file", None)
    sock = M.sock
    if f is None:
        return b""
    try:
        sock.settimeout(0.2)
        data = f.peek(65536)
        if data:
            return f.read(len(data))
    except (socket.timeout, TimeoutError, OSError, ValueError):
        pass
    return b""


class _Idle(object):
    """登录、EXAMINE 之后的 IMAP 连接：自己按行读（带超时不丢数据），只发 IDLE / DONE / LOGOUT。"""

    def __init__(self, sock, pending=b""):
        self.sock = sock
        self.buf = bytearray(pending or b"")
        self.n = 0
        self.tag = None
        _keepalive(sock)

    def _send(self, b):
        try:
            self.sock.settimeout(IDLE_REPLY)
            self.sock.sendall(b)
        except OSError as e:
            raise _IdleDead("发送失败：%s" % str(e)[:40])

    def read_line(self, timeout):
        """读一行（去掉 CRLF；行尾的 {n} 字面量连同后面的内容一起吞掉）；超时返回 None。"""
        end = time.time() + timeout
        while True:
            i = self.buf.find(b"\r\n")
            if i >= 0:
                line = bytes(self.buf[:i])
                m = re.search(rb"\{(\d+)\}\Z", line)
                if m:
                    need = i + 2 + int(m.group(1))
                    if len(self.buf) < need:
                        if not self._fill(end):
                            return None
                        continue
                    j = self.buf.find(b"\r\n", need)
                    if j < 0:
                        if not self._fill(end):
                            return None
                        continue
                    line = line + b" " + bytes(self.buf[need:j])
                    del self.buf[:j + 2]
                    return line
                del self.buf[:i + 2]
                return line
            if len(self.buf) > 1024 * 1024:
                raise _IdleDead("服务器返回的行太长")
            if not self._fill(end):
                return None

    def _fill(self, end):
        wait = end - time.time()
        if wait <= 0:
            return False
        try:
            self.sock.settimeout(max(0.01, wait))
            chunk = self.sock.recv(65536)
        except (socket.timeout, TimeoutError):
            return False
        except ssl.SSLWantReadError:
            return False
        except OSError as e:
            raise _IdleDead(str(e)[:40] or "连接断开")
        if not chunk:
            raise _IdleDead("服务器关闭了连接")
        self.buf += chunk
        return True

    def _wait_tagged(self, tag, timeout):
        end = time.time() + timeout
        while time.time() < end:
            line = self.read_line(max(0.05, end - time.time()))
            if line is None:
                continue
            if line.startswith(tag + b" "):
                return line
            if re.match(rb"\*\s+BYE\b", line, re.I):
                raise _IdleDead("服务器断开")
        raise _IdleDead("%d 秒没回应" % timeout)

    def idle(self):
        self.n += 1
        self.tag = b"RT%d" % self.n
        self._send(self.tag + b" IDLE\r\n")
        end = time.time() + IDLE_REPLY
        while time.time() < end:
            line = self.read_line(max(0.05, end - time.time()))
            if line is None:
                continue
            if line.startswith(b"+"):
                return True
            if line.startswith(self.tag + b" "):
                raise _IdleRefused()
            if re.match(rb"\*\s+BYE\b", line, re.I):
                raise _IdleDead("服务器断开")
        raise _IdleDead("IDLE %d 秒没回应" % IDLE_REPLY)

    def done(self):
        self._send(b"DONE\r\n")
        line = self._wait_tagged(self.tag, IDLE_REPLY)
        if not re.match(rb"\S+\s+OK\b", line, re.I):
            raise _IdleDead("IDLE 结束时服务器返回异常")

    def logout(self):
        try:
            self.sock.settimeout(2)
            self.sock.sendall(b"DONE\r\nRTX LOGOUT\r\n")
        except OSError:
            pass

    def abort(self, close=True):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if close:
            try:
                self.sock.close()
            except OSError:
                pass


def _keepalive(sock):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for opt, val in (("TCP_KEEPIDLE", 120), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 4)):
            if hasattr(socket, opt):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
    except (OSError, AttributeError):
        pass


def _json(s):
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return None


def ws_url(base, token, scope="inbox"):
    """cloud-mail 的 /realtime 地址：和它自己的前端一样只取域名（不带子路径），令牌放 query。"""
    try:
        p = urllib.parse.urlsplit(base or "")
    except ValueError:
        return ""
    if p.scheme not in ("https", "http") or not p.netloc:
        return ""
    q = [("token", token)]
    if scope and scope != "inbox":
        q.append(("scope", scope))
    return "%s://%s/realtime?%s" % ("wss" if p.scheme == "https" else "ws", p.netloc, urllib.parse.urlencode(q))
