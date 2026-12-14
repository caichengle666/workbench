"""最小 WebSocket 客户端（RFC 6455，只用标准库 socket + ssl），给 cloud-mail 的 /realtime 实时推送用（2026-12-14）。

只做客户端需要的：
- 握手：GET + Upgrade，校验 101 和 Sec-WebSocket-Accept；不是 101 抛 HandshakeError（带 HTTP 状态码，方便判断
  「这个 cloud-mail 没有 /realtime」）。不跟重定向、不走代理；wss 校验证书（ssl.create_default_context + SNI）。
- 收：自己维护缓冲区按帧解析（超时不丢半帧），分片（continuation）拼接，控制帧可插在分片中间；
  ping 自动回 pong；close 回 close 后抛 Closed(code, reason)。单条消息上限 max_msg，超了按 1009 关掉。
- 发：客户端帧一律加掩码；send_text / ping / close。
- 不支持扩展（permessage-deflate 等）：握手里不申请，服务器硬塞了 RSV 位就按协议错误断开。
令牌放在 URL 里（cloud-mail 就这么认），所以本模块绝不打印 URL。
"""
import base64
import hashlib
import os
import socket
import ssl
import struct
import time
import urllib.parse

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
HEAD_MAX = 64 * 1024
MSG_MAX = 1024 * 1024

OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WSError(Exception):
    pass


class HandshakeError(WSError):
    def __init__(self, status, msg=""):
        WSError.__init__(self, msg or "WebSocket 握手失败（HTTP %s）" % status)
        self.status = status


class Closed(WSError):
    def __init__(self, code=1005, reason=""):
        WSError.__init__(self, "WebSocket 已关闭（%s）" % code)
        self.code = code
        self.reason = reason


def _mask(data, key):
    n = len(data)
    if not n:
        return b""
    k = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(n, "big")


def accept_of(key):
    return base64.b64encode(hashlib.sha1(key.encode("ascii") + GUID).digest()).decode("ascii")


def build_frame(op, payload=b"", fin=True, mask=True):
    b1 = (0x80 if fin else 0) | (op & 0x0F)
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head = struct.pack("!BB", b1, mbit | n)
    elif n < 65536:
        head = struct.pack("!BBH", b1, mbit | 126, n)
    else:
        head = struct.pack("!BBQ", b1, mbit | 127, n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + _mask(payload, key)


def parse_frame(buf, max_len=MSG_MAX):
    """从缓冲区头上解析一帧：返回 (fin, op, payload, 用掉的字节数)；不完整返回 None。"""
    if len(buf) < 2:
        return None
    b1, b2 = buf[0], buf[1]
    if b1 & 0x70:
        raise WSError("服务器用了没协商的扩展（RSV 位）")
    fin, op = bool(b1 & 0x80), b1 & 0x0F
    masked, n = bool(b2 & 0x80), b2 & 0x7F
    i = 2
    if n == 126:
        if len(buf) < 4:
            return None
        n = struct.unpack("!H", buf[2:4])[0]
        i = 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n = struct.unpack("!Q", buf[2:10])[0]
        i = 10
    if op >= 0x8 and (n > 125 or not fin):
        raise WSError("控制帧不合法")
    if n > max_len:
        raise WSError("消息太大")
    key = b""
    if masked:
        if len(buf) < i + 4:
            return None
        key = bytes(buf[i:i + 4])
        i += 4
    if len(buf) < i + n:
        return None
    payload = bytes(buf[i:i + n])
    if masked:
        payload = _mask(payload, key)
    return fin, op, payload, i + n


class WebSocket(object):
    def __init__(self, sock, leftover=b"", max_msg=MSG_MAX):
        self.sock = sock
        self.buf = bytearray(leftover)
        self.max_msg = max_msg
        self._frag_op = None
        self._frag = bytearray()
        self.closed = False
        self._close_sent = False
        self.last_rx = time.time()
        self.last_pong = 0.0

    # ------------------------------------------------------------ 建连
    @classmethod
    def connect(cls, url, headers=None, timeout=15, max_msg=MSG_MAX):
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("ws", "wss") or not p.hostname:
            raise WSError("WebSocket 地址不对")
        port = p.port or (443 if p.scheme == "wss" else 80)
        path = (p.path or "/") + ("?" + p.query if p.query else "")
        try:
            raw = socket.create_connection((p.hostname, port), timeout=timeout)
        except OSError as e:
            raise WSError("连不上 %s（%s）" % (p.hostname, (getattr(e, "strerror", None) or str(e))[:60]))
        sock = raw
        try:
            raw.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if p.scheme == "wss":
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(raw, server_hostname=p.hostname)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            host = p.hostname if ":" not in p.hostname else "[%s]" % p.hostname
            if p.port and p.port not in (80, 443):
                host += ":%d" % p.port
            lines = ["GET %s HTTP/1.1" % path, "Host: %s" % host, "Upgrade: websocket", "Connection: Upgrade",
                     "Sec-WebSocket-Key: %s" % key, "Sec-WebSocket-Version: 13"]
            for k, v in (headers or {}).items():
                if "\r" in str(k) + str(v) or "\n" in str(k) + str(v):
                    raise WSError("请求头不合法")
                lines.append("%s: %s" % (k, v))
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WSError("握手时连接被关闭")
                buf += chunk
                if len(buf) > HEAD_MAX:
                    raise WSError("握手响应太大")
            head, rest = buf.split(b"\r\n\r\n", 1)
            hl = head.decode("iso-8859-1").split("\r\n")
            parts = hl[0].split(" ", 2)
            try:
                status = int(parts[1])
            except (IndexError, ValueError):
                raise WSError("握手响应不是 HTTP")
            hd = {}
            for ln in hl[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hd[k.strip().lower()] = v.strip()
            if status != 101:
                raise HandshakeError(status)
            if hd.get("upgrade", "").lower() != "websocket" or "upgrade" not in hd.get("connection", "").lower():
                raise WSError("握手响应缺 Upgrade 头")
            if hd.get("sec-websocket-accept") != accept_of(key):
                raise WSError("握手校验失败（Sec-WebSocket-Accept 不对）")
            if hd.get("sec-websocket-extensions"):
                raise WSError("服务器要求了没申请的扩展")
        except (socket.timeout, TimeoutError):
            _close_quiet(sock)
            raise WSError("WebSocket 握手超时")
        except ssl.SSLError as e:
            _close_quiet(sock)
            raise WSError("加密连接失败（%s）" % str(e)[:60])
        except WSError:
            _close_quiet(sock)
            raise
        except OSError as e:
            _close_quiet(sock)
            raise WSError("握手时连接断开（%s）" % str(e)[:60])
        return cls(sock, rest, max_msg)

    # ------------------------------------------------------------ 发
    def _send(self, op, payload=b""):
        try:
            self.sock.sendall(build_frame(op, payload))
        except OSError as e:
            self.closed = True
            raise WSError("发送失败（%s）" % str(e)[:60])

    def send_text(self, s):
        self._send(OP_TEXT, s.encode("utf-8"))

    def ping(self, data=b""):
        self._send(OP_PING, data[:125])

    def close(self, code=1000, reason="", wait=2.0):
        """发 close 帧，最多等 wait 秒对方回 close，然后关 socket。重复调用无害。"""
        if not self.closed and not self._close_sent:
            self._close_sent = True
            try:
                self.sock.sendall(build_frame(OP_CLOSE, struct.pack("!H", code) + reason.encode("utf-8")[:120]))
            except OSError:
                pass
            end = time.time() + max(0.0, wait)
            while time.time() < end:
                try:
                    if self.recv(timeout=max(0.05, end - time.time())) is None:
                        continue
                except WSError:
                    break
        self.closed = True
        _close_quiet(self.sock)

    def abort(self, close=True):
        """直接掐断 socket（不发 close 帧）。别的线程叫停时传 close=False：只 shutdown，正在 recv 的线程马上出错返回，
        由它自己再 abort() 关掉。"""
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if close:
            _close_quiet(self.sock)

    # ------------------------------------------------------------ 收
    def recv(self, timeout=None):
        """收一条消息：("text", str) / ("binary", bytes)；timeout 秒内没有完整消息返回 None。
        ping 自动回 pong；对方关闭抛 Closed；协议错误 / 连接断开抛 WSError。"""
        end = None if timeout is None else time.time() + timeout
        while True:
            fr = None
            try:
                fr = parse_frame(self.buf, self.max_msg)
            except WSError as e:
                self._fail(1002 if "太大" not in str(e) else 1009)
                raise
            if fr is not None:
                fin, op, payload, used = fr
                del self.buf[:used]
                self.last_rx = time.time()
                out = self._on_frame(fin, op, payload)
                if out is not None:
                    return out
                continue
            if self.closed:
                raise Closed(1006, "")
            wait = None if end is None else end - time.time()
            if wait is not None and wait <= 0:
                return None
            try:
                self.sock.settimeout(wait if wait is None else max(0.01, wait))
                chunk = self.sock.recv(65536)
            except (socket.timeout, TimeoutError):
                return None
            except ssl.SSLWantReadError:
                return None
            except OSError as e:
                self.closed = True
                raise WSError("连接断开（%s）" % str(e)[:60])
            if not chunk:
                self.closed = True
                raise Closed(1006, "")
            self.buf += chunk

    def _on_frame(self, fin, op, payload):
        if op == OP_PING:
            if not self._close_sent:
                try:
                    self.sock.sendall(build_frame(OP_PONG, payload))
                except OSError:
                    pass
            return None
        if op == OP_PONG:
            self.last_pong = time.time()
            return None
        if op == OP_CLOSE:
            code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1005
            reason = payload[2:].decode("utf-8", "replace")[:120]
            if not self._close_sent:
                self._close_sent = True
                try:
                    self.sock.sendall(build_frame(OP_CLOSE, payload[:2]))
                except OSError:
                    pass
            self.closed = True
            _close_quiet(self.sock)
            raise Closed(code, reason)
        if op in (OP_TEXT, OP_BIN):
            if self._frag_op is not None:
                self._fail(1002)
                raise WSError("分片没收完又来了新消息")
            if fin:
                return self._deliver(op, payload)
            self._frag_op, self._frag = op, bytearray(payload)
            return None
        if op == OP_CONT:
            if self._frag_op is None:
                self._fail(1002)
                raise WSError("没有开头的分片")
            self._frag += payload
            if len(self._frag) > self.max_msg:
                self._fail(1009)
                raise WSError("消息太大")
            if not fin:
                return None
            op, data = self._frag_op, bytes(self._frag)
            self._frag_op, self._frag = None, bytearray()
            return self._deliver(op, data)
        self._fail(1002)
        raise WSError("不认识的帧类型 %d" % op)

    def _deliver(self, op, data):
        if op == OP_BIN:
            return "binary", data
        try:
            return "text", data.decode("utf-8")
        except UnicodeDecodeError:
            self._fail(1007)
            raise WSError("文本消息不是 UTF-8")

    def _fail(self, code):
        if not self._close_sent:
            self._close_sent = True
            try:
                self.sock.sendall(build_frame(OP_CLOSE, struct.pack("!H", code)))
            except OSError:
                pass
        self.closed = True
        _close_quiet(self.sock)


def _close_quiet(sock):
    try:
        sock.close()
    except Exception:
        pass
