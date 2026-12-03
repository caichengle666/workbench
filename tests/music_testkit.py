"""音乐源测试的公共夹具（test_music_*.py 用）：临时状态目录、工作台测试服务器、可编程的假上游（http.server）。

必须在 import app 之前导入本模块（它先设 WB_STATE_DIR 和 NO_PROXY）。
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import http.client
import json
import os
import shutil
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = tempfile.mkdtemp(prefix="wb-test-music-")
os.environ["WB_STATE_DIR"] = STATE
for _k in ("NO_PROXY", "no_proxy"):
    os.environ[_k] = "127.0.0.1,localhost"
atexit.register(shutil.rmtree, STATE, True)

import app  # noqa: E402

app.AUTH["is_default"] = False
TOKEN = "music-test-session"
app._SESSIONS[TOKEN] = 9999999999


class _FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _go(self, method):
        u = urllib.parse.urlsplit(self.path)
        ln = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(ln) if ln else b""
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query, keep_blank_values=True).items()}
        if body and "x-www-form-urlencoded" in (self.headers.get("Content-Type") or ""):
            form = {k: v[0] for k, v in urllib.parse.parse_qs(body.decode(), keep_blank_values=True).items()}
        else:
            form = {}
        req = {"method": method, "path": u.path, "q": q, "form": form, "body": body,
               "headers": {k.lower(): v for k, v in self.headers.items()}}
        self.server.calls.append(req)
        try:
            status, headers, out = self.server.route(req)
        except Exception as e:   # 测试写错了：回 500 并记下
            self.server.errors.append(repr(e))
            status, headers, out = 500, {}, b"fake error"
        items = list(headers.items()) if isinstance(headers, dict) else list(headers)   # 列表可以放多个同名头（Set-Cookie）
        if isinstance(out, (dict, list)):
            out = json.dumps(out, ensure_ascii=False).encode()
            items.insert(0, ("Content-Type", "application/json"))
        self.send_response(status)
        for k, v in items:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        self._go("GET")

    def do_POST(self):
        self._go("POST")


class Fake(object):
    """假上游：route(req) -> (status, headers, body|dict)。headers 可以是 dict 或 [(名, 值)] 列表。calls 记下每个请求。"""

    def __init__(self, route, host="127.0.0.1"):
        self.srv = ThreadingHTTPServer((host, 0), _FakeHandler)
        self.srv.route = route
        self.srv.calls = []
        self.srv.errors = []
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def url(self):
        return "http://%s:%d" % self.srv.server_address[:2]

    @property
    def calls(self):
        return self.srv.calls

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class App(object):
    def __init__(self):
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.bodies = []          # 所有响应体（检查有没有泄露凭据）

    def req(self, method, path, body=None, headers=None, auth=True, xwb=True):
        h = dict(headers or {})
        if auth:
            h["Cookie"] = "wb_sess=" + TOKEN
        if xwb:
            h["X-WB"] = "1"
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_port, timeout=30)
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        raw = r.read()
        hd = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        self.bodies.append(raw + json.dumps(hd).encode())
        return r.status, hd, raw

    def js(self, method, path, body=None, **kw):
        st, hd, raw = self.req(method, path, body, **kw)
        try:
            return st, json.loads(raw.decode() or "{}")
        except ValueError:
            return st, {"_raw": raw[:200].decode("utf-8", "replace")}

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def reset_state():
    """删掉音乐源相关的运行文件（每个测试独立）。"""
    from wbcore import player, music
    for p in (player.NAVIDROME_FILE, music.sources_file(), os.path.join(STATE, "data", "music", "netease.json"),
              os.path.join(STATE, "data", "player_state.json")):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    import importlib
    from wbcore.music import subsonic
    subsonic.forget()
    for name in ("netease", "jellyfin"):
        try:
            mod = importlib.import_module("wbcore.music." + name)
        except ImportError:
            continue
        for d in ("_urls", "_pics", "_status", "_qr", "_tokens", "_devices"):
            if hasattr(mod, d):
                getattr(mod, d).clear()


def png(w, h, pixel):
    """生成一张真 PNG（截图里的二维码/封面/头像用）：pixel(x, y) -> (r, g, b)。"""
    import struct
    import zlib
    raw = b"".join(b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(w)) for y in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def fake_qr_png():
    """像二维码的黑白方块图（假的，不能扫）。"""
    import hashlib
    bits = hashlib.sha256(b"wbp").digest() * 4

    def px(x, y):
        cx, cy = x // 8, y // 8
        finder = any(ox <= cx < ox + 7 and oy <= cy < oy + 7 for ox, oy in ((0, 0), (18, 0), (0, 18)))
        if finder:
            ix, iy = cx % 18 if cx < 7 or cx >= 18 else cx, cy % 18 if cy < 7 or cy >= 18 else cy
            ix, iy = (cx if cx < 7 else cx - 18), (cy if cy < 7 else cy - 18)
            on = ix in (0, 6) or iy in (0, 6) or (2 <= ix <= 4 and 2 <= iy <= 4)
        else:
            on = bits[(cx * 25 + cy) % len(bits)] & (1 << ((cx + cy) % 8))
        return (17, 17, 17) if on else (255, 255, 255)
    return png(200, 200, px)
