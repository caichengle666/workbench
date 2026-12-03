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
import base64
import glob
import http.client
import json
import os
import struct
import threading
import time
import unittest
import zlib
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
from wbcore import chat as chat_mod
from wbcore.plugins import packs as ext_module
from wbcore.plugins import capabilities as caps
from wbcore.plugins import events, rules
from packs.files import clip, clipweb, core

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

UA_IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"
UA_WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
UA_MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36"
UA_ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"


def png(w=2, h=2, rgb=(15, 118, 110)):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class ClipBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = "clip-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.pack_state_patch = patch.object(ext_module, "_packs_state", return_value={"files": True})
        cls.pack_state_patch.start()
        ext_module._enabled_cache["map"] = None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port
        toks = app.agent_tokens()
        cls.aid = chat_mod.CHAT_AGENTS[0][0]
        cls.atok = toks[cls.aid]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        app._SESSIONS.pop(cls.token, None)
        cls.pack_state_patch.stop()
        ext_module._enabled_cache["map"] = None

    def setUp(self):
        shutil_root = clip.root()
        if os.path.isdir(shutil_root):
            _shutil.rmtree(shutil_root)
        self.pushes = []
        self.push_ev = threading.Event()

    # ---- helpers ----
    def req(self, method, path, body=None, headers=None, auth=True, xwb=True, agent=None, ua=UA_WIN):
        h = {"Connection": "close", "User-Agent": ua}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if agent:
            h["Authorization"] = "Bearer " + agent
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

    def send_text(self, text, **k):
        return self.js("POST", "/api/files/clip", {"text": text}, **k)

    def send_img(self, data, ctype="image/png", **k):
        hd = dict(k.pop("headers", {}) or {})
        hd["Content-Type"] = ctype
        return self.js("POST", "/api/files/clip", data, headers=hd, **k)

    def items(self):
        st, r = self.js("GET", "/api/files/clip")
        self.assertEqual(st, 200, r)
        return r["items"]

    def tool(self, cap, params, tok=None):
        return self.js("POST", "/api/agent/plugins/call", {"capability": cap, "params": params},
                       auth=False, xwb=False, agent=tok or self.atok)

    def fake_push(self):
        """webpush 打桩：记下 send 的参数，不真发。"""
        def send(*a, **k):
            self.pushes.append(a)
            self.push_ev.set()
            return []
        return patch.multiple(clipweb.webpush, send=send, has_subs=lambda: True)


class CreateTest(ClipBase):
    def test_text_and_device(self):
        st, r = self.send_text("样品 A 7820\r\n第二行\x07", ua=UA_IPHONE)
        self.assertEqual(st, 200, r)
        it = r["item"]
        self.assertEqual((it["kind"], it["text"], it["device"]), ("text", "样品 A 7820\n第二行", "iPhone"))
        for ua, dev in ((UA_ANDROID, "Android"), (UA_MAC, "Mac"), (UA_WIN, "Windows"), ("curl/8", "浏览器")):
            self.assertEqual(clip.device_of(ua), dev)
        self.assertEqual(self.items()[0]["id"], it["id"])
        p = os.path.join(clip.root(), "clip.json")
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)

    def test_text_limits(self):
        self.assertEqual(self.send_text("   \n ")[0], 400)
        self.assertEqual(self.send_text(123)[0], 400)
        self.assertEqual(self.js("POST", "/api/files/clip", {"txt": "x"})[0], 400)
        self.assertEqual(self.js("POST", "/api/files/clip", b"{bad", headers={"Content-Type": "application/json"})[0], 400)
        ok = "字" * (clip.TEXT_MAX // 3)                    # 正好 64KB 以内
        self.assertEqual(self.send_text(ok)[0], 200)
        st, r = self.send_text("字" * (clip.TEXT_MAX // 3 + 1))   # 超 64KB（UTF-8 字节）
        self.assertEqual(st, 413, r)
        try:
            st, r = self.js("POST", "/api/files/clip", b"x" * (clip.JSON_BODY_MAX + 1), headers={"Content-Type": "application/json"})
            self.assertEqual(st, 413)
        except (BrokenPipeError, ConnectionResetError):
            pass    # 服务端按 Content-Length 先回 413 并断开，客户端还在发送时会断管，同样算拒绝（同 test_notes_pack）
        self.assertEqual(len(self.items()), 1)

    def test_image_ok_and_served_with_auth(self):
        data = png(3, 2)
        st, r = self.send_img(data, ua=UA_MAC)
        self.assertEqual(st, 200, r)
        it = r["item"]
        self.assertEqual((it["kind"], it["mime"], it["size"], it["w"], it["h"], it["device"]), ("image", "image/png", len(data), 3, 2, "Mac"))
        path = os.path.join(clip.root(), "img", it["id"] + ".png")
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        st, hd, raw = self.req("GET", "/api/files/clip/img?id=" + it["id"], xwb=False)
        self.assertEqual((st, raw), (200, data))
        self.assertEqual(hd["content-type"], "image/png")
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertIn("sandbox", hd["content-security-policy"])
        st, hd, raw = self.req("GET", "/api/files/clip/img?id=" + it["id"] + "&dl=1", xwb=False)
        self.assertTrue(hd["content-disposition"].startswith("attachment"))
        st, hd, raw = self.req("GET", "/api/files/clip/img?id=" + it["id"] + "&thumb=1", xwb=False)
        self.assertEqual(st, 200)
        self.assertEqual(self.req("GET", "/api/files/clip/img?id=" + it["id"], auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/files/clip/img?id=" + "0" * 32)[0], 404)
        self.assertEqual(self.req("GET", "/api/files/clip/img?id=../../x")[0], 404)
        # 图片不在快传的文件列表里，也不占快传的保留 / 清理
        self.assertEqual(core.all_meta(), [])
        core.cleanup()
        self.assertTrue(os.path.isfile(path))

    def test_image_types_and_magic(self):
        for ctype, data in (("image/jpeg", b"\xff\xd8\xff\xe0" + b"0" * 20), ("image/gif", b"GIF89a" + b"0" * 20),
                            ("image/webp", b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"0" * 10), ("image/jpg", b"\xff\xd8\xff\xdb" + b"1" * 9)):
            st, r = self.send_img(data, ctype)
            self.assertEqual(st, 200, (ctype, r))
        self.assertEqual(self.send_img(b"<html><script>alert(1)</script></html>", "image/png")[0], 415)    # 伪造（魔数不对）
        self.assertEqual(self.send_img(b"\x89PNG\r\n\x1a\n" + b"0" * 8, "image/svg+xml")[0], 415)     # 类型白名单
        self.assertEqual(self.send_img(b"<svg/>", "image/svg+xml")[0], 415)
        self.assertEqual(self.send_img(png(), "text/plain")[0], 415)
        self.assertEqual(self.send_img(b"", "image/png")[0], 400)
        # 声明 png、实际是 jpeg：按魔数存成 jpeg
        st, r = self.send_img(b"\xff\xd8\xff\xe0" + b"2" * 20, "image/png")
        self.assertEqual((st, r["item"]["mime"]), (200, "image/jpeg"))
        with patch.object(clip, "IMAGE_MAX", 100):
            self.assertEqual(self.send_img(png(40, 40, (1, 2, 3)) + b"0" * 200, "image/png")[0], 413)
        left = os.listdir(os.path.join(clip.root(), "img"))
        self.assertFalse([n for n in left if n.startswith(".up-")], "临时文件都删了")
        self.assertEqual(len(left), 5)


class LimitTest(ClipBase):
    def test_cap_50_keeps_pinned_and_removes_images(self):
        st, r = self.send_img(png())
        first_img = r["item"]["id"]
        st, r = self.send_img(png(4, 4))
        pinned_img = r["item"]["id"]
        self.assertEqual(self.js("POST", "/api/files/clip/pin", {"id": pinned_img, "pinned": True})[0], 200)
        for i in range(clip.MAX_ITEMS):
            clip.add_text("第 %d 条" % i, "Windows")
        its = self.items()
        ids = [x["id"] for x in its]
        self.assertNotIn(first_img, ids, "最旧的未置顶图片被挤掉")
        self.assertIn(pinned_img, ids, "置顶的不计入、保留")
        self.assertEqual(len([x for x in its if not x["pinned"]]), clip.MAX_ITEMS)
        imgs = os.listdir(os.path.join(clip.root(), "img"))
        self.assertEqual(imgs, [pinned_img + ".png"], "被挤掉的图片文件一起删了")
        self.assertEqual(its[0]["text"], "第 49 条")
        # 置顶上限
        with patch.object(clip, "PIN_MAX", 1):
            st, r = self.js("POST", "/api/files/clip/pin", {"id": its[0]["id"], "pinned": True})
            self.assertEqual(st, 409, r)

    def test_expiry(self):
        self.send_text("旧的")
        st, r = self.send_img(png())
        old_img = r["item"]["id"]
        self.send_text("置顶旧的")
        pid = self.items()[0]["id"]
        self.js("POST", "/api/files/clip/pin", {"id": pid, "pinned": True})
        now = time.time()
        self.assertEqual(clip.cleanup(now + 6 * 86400), 0)
        self.assertEqual(clip.cleanup(now + 8 * 86400), 2)     # 默认 7 天
        left = clip.listing(now=now + 8 * 86400)["items"]
        self.assertEqual([x["id"] for x in left], [pid])
        self.assertFalse(os.path.exists(os.path.join(clip.root(), "img", old_img + ".png")))
        self.send_text("新的")
        with patch.object(clip, "keep_days", return_value=0):   # 0 = 不过期
            self.assertEqual(clip.cleanup(now + 400 * 86400), 0)
        with patch.object(clip, "keep_days", return_value=1):
            self.assertEqual(clip.cleanup(now + 2 * 86400), 1)
        # 设置在插件页存、读回、越界夹回
        st, r = self.js("POST", "/api/plugin-admin/settings", {"id": "files", "values": {"files_clip_keep_days": "999", "files_clip_notify": "0"}})
        self.assertEqual(st, 200, r)
        try:
            s = self.js("GET", "/api/files/clip")[1]["settings"]
            self.assertEqual((s["keep_days"], s["notify"]), (365, False))
            self.assertEqual(self.js("GET", "/api/files/list")[1]["settings"]["clip"]["keep_days"], 365)
        finally:
            self.js("POST", "/api/plugin-admin/settings", {"id": "files", "values": {"files_clip_keep_days": "", "files_clip_notify": ""}})
        self.assertEqual(clip.keep_days(), 7)
        self.assertTrue(clip.notify_on())

    def test_orphan_cleanup(self):
        clip.ensure_dirs()
        orphan = os.path.join(clip.root(), "img", "f" * 32 + ".png")
        part = os.path.join(clip.root(), "img", ".up-x.part")
        for p in (orphan, part):
            with open(p, "wb") as f:
                f.write(b"x")
        clip.cleanup(time.time() + 7200)
        self.assertFalse(os.path.exists(orphan))
        self.assertFalse(os.path.exists(part))


class OpsTest(ClipBase):
    def test_pin_delete_clear(self):
        a = self.send_text("a")[1]["item"]["id"]
        b = self.send_text("b")[1]["item"]["id"]
        c = self.send_img(png())[1]["item"]["id"]
        st, r = self.js("POST", "/api/files/clip/pin", {"id": a, "pinned": True})
        self.assertEqual((st, r["item"]["pinned"]), (200, True))
        self.assertEqual(self.js("POST", "/api/files/clip/pin", {"id": "z" * 32, "pinned": True})[0], 400)
        self.assertEqual(self.js("POST", "/api/files/clip/pin", {"id": "0" * 32, "pinned": True})[0], 404)
        self.assertEqual(self.js("POST", "/api/files/clip/delete", {"id": b})[0], 200)
        self.assertEqual(self.js("POST", "/api/files/clip/delete", {"id": b})[0], 404)
        self.assertEqual(self.js("POST", "/api/files/clip/delete", {})[0], 400)
        st, r = self.js("POST", "/api/files/clip/clear", {})
        self.assertEqual((st, r["deleted"]), (200, 1))
        self.assertEqual([x["id"] for x in self.items()], [a])
        self.assertEqual(os.listdir(os.path.join(clip.root(), "img")), [], "清空时图片一起删")
        self.assertNotIn(c, [x["id"] for x in self.items()])
        self.assertEqual(self.js("POST", "/api/files/clip/pin", {"id": a, "pinned": False})[1]["item"]["pinned"], False)

    def test_since(self):
        st, r = self.js("GET", "/api/files/clip")
        rev = r["rev"]
        self.assertTrue(r["changed"])
        st, r = self.js("GET", "/api/files/clip?since=%s" % rev)
        self.assertEqual((r["changed"], r["items"], r["rev"]), (False, [], rev))
        self.send_text("x")
        st, r = self.js("GET", "/api/files/clip?since=%s" % rev)
        self.assertTrue(r["changed"])
        self.assertEqual(len(r["items"]), 1)
        self.assertGreater(r["rev"], rev)
        self.assertEqual(r["items"][0]["seq"], r["rev"])
        rev2 = r["rev"]
        self.js("POST", "/api/files/clip/pin", {"id": r["items"][0]["id"], "pinned": True})
        self.assertTrue(self.js("GET", "/api/files/clip?since=%s" % rev2)[1]["changed"], "置顶也算变化")
        self.assertTrue(self.js("GET", "/api/files/clip?since=abc")[1]["changed"])

    def test_corrupt_json(self):
        self.send_text("x")
        p = os.path.join(clip.root(), "clip.json")
        with open(p, "w") as f:
            f.write("{坏的")
        st, r = self.js("GET", "/api/files/clip")
        self.assertEqual((st, r["items"]), (200, []))
        self.assertTrue(glob.glob(p + ".bad-*"), "坏文件留了备份")
        self.assertEqual(self.send_text("y")[0], 200)
        with open(p, "w") as f:
            json.dump({"items": [{"id": "bad"}, {"id": "a" * 32, "kind": "text", "text": "ok", "created": int(time.time())}, "x"], "rev": "zz"}, f)
        self.assertEqual([x["id"] for x in self.items()], ["a" * 32], "坏条目丢掉，好的留着")

    def test_concurrent_writes(self):
        errs = []

        def worker(i):
            try:
                if i % 3 == 0:
                    st, r = self.send_img(png(1 + i % 4, 1))
                else:
                    st, r = self.send_text("并发 %d" % i)
                if st != 200:
                    errs.append((st, r))
            except Exception as e:
                errs.append(e)
        ts = [threading.Thread(target=worker, args=(i,)) for i in range(24)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertEqual(errs, [])
        its = self.items()
        self.assertEqual(len(its), 24)
        self.assertEqual(len({x["id"] for x in its}), 24)
        self.assertEqual(len(os.listdir(os.path.join(clip.root(), "img"))), 8)
        with open(os.path.join(clip.root(), "clip.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["rev"], 24)


class AuthTest(ClipBase):
    def test_login_xwb_same_origin(self):
        it = self.send_text("x")[1]["item"]
        self.assertEqual(self.req("GET", "/api/files/clip", auth=False)[0], 401)
        self.assertEqual(self.send_text("x", auth=False)[0], 401)
        self.assertEqual(self.js("POST", "/api/files/clip/pin", {"id": it["id"], "pinned": True}, auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/files/clip", xwb=False)[0], 403)
        self.assertEqual(self.send_text("x", xwb=False)[0], 403)
        self.assertEqual(self.send_img(png(), xwb=False)[0], 403)
        for path in ("/api/files/clip/pin", "/api/files/clip/delete", "/api/files/clip/clear"):
            self.assertEqual(self.js("POST", path, {"id": it["id"]}, xwb=False)[0], 403, path)
            self.assertEqual(self.js("POST", path, {"id": it["id"]}, headers={"Origin": "https://evil.example"})[0], 403, path)
            self.assertEqual(self.js("POST", path, {"id": it["id"]}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403, path)
        self.assertEqual(self.send_text("x", headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.send_text("x", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.send_img(png(), headers={"Sec-Fetch-Site": "same-site"})[0], 403)
        self.assertEqual(self.send_text("同源", headers={"Origin": "http://127.0.0.1:%d" % self.port, "Sec-Fetch-Site": "same-origin"})[0], 200)
        self.assertEqual(len(self.items()), 2)
        self.assertEqual(self.js("POST", "/api/files/clip", b"abc", headers={"Content-Type": "text/plain"})[0], 415)

    def test_disabled_pack_has_no_routes(self):
        with patch.object(ext_module, "_packs_state", return_value={"files": False}):
            ext_module._enabled_cache["map"] = None
            try:
                self.assertEqual(self.req("GET", "/api/files/clip")[0], 404)
                self.assertNotEqual(self.send_text("x")[0], 200)
                code, out = caps.call("core", "clip.latest", {})
                self.assertEqual(code, 409)
            finally:
                ext_module._enabled_cache["map"] = None


class PushTest(ClipBase):
    def test_push_text_image_exclude_and_switch(self):
        ep = "https://push.example/abc"
        with self.fake_push():
            self.send_text("剪贴板测试 " + "很长" * 50, ua=UA_IPHONE, headers={"X-WB-Push": ep})
            self.assertTrue(self.push_ev.wait(5))
            title, body, url, tag = self.pushes[0][:4]
            self.assertEqual((title, url, tag), ("剪贴板", "/?mode=files&view=clip", "wb-clip"))
            self.assertTrue(body.startswith("iPhone · 剪贴板测试 很长"))
            self.assertLessEqual(len(body.split(" · ", 1)[1]), 61)
            self.assertEqual(self.pushes[0][6], ep, "排除发送设备自己")
            self.push_ev.clear()
            self.send_img(png(), headers={"X-WB-Push": "javascript:x"})
            self.assertTrue(self.push_ev.wait(5))
            self.assertEqual(self.pushes[1][1], "Windows · [图片]")
            self.assertIsNone(self.pushes[1][6], "不是 https 的推送地址不认")
            self.push_ev.clear()
            with patch.object(clip, "notify_on", return_value=False):
                self.send_text("不推")
                self.assertFalse(self.push_ev.wait(0.5))
        self.assertEqual(len(self.pushes), 2)

    def test_webpush_exclude_param(self):
        from wbcore import webpush
        subs = [{"id": "a1", "endpoint": "https://p.example/a", "p256dh": "AA", "auth": "AA"},
                {"id": "b2", "endpoint": "https://p.example/b", "p256dh": "AA", "auth": "AA"}]
        sent = []
        with patch.object(webpush, "_load", return_value={"subs": subs, "prefs": {}}), \
                patch.object(webpush, "_save"), patch.object(webpush, "encrypt_payload", return_value=b"x"), \
                patch.object(webpush, "SENDER", lambda s, *a: (sent.append(s["id"]) or (201, ""))):
            webpush.send("t", "b", "/", "x", exclude="https://p.example/a")
            self.assertEqual(sent, ["b2"])
            webpush.send("t", "b")
            self.assertEqual(sent, ["b2", "a1", "b2"])


class CapabilityTest(ClipBase):
    def tearDown(self):
        from wbcore import agent_confirm
        agent_confirm.set_direct(True)

    def test_latest(self):
        self.send_text("一")
        self.send_img(png())
        self.send_text("三")
        st, r = self.tool("clip.latest", {"limit": 2})
        self.assertEqual(st, 200, r)
        self.assertEqual([x["kind"] for x in r["items"]], ["text", "image"])
        self.assertEqual(r["items"][0]["text"], "三")
        self.assertEqual(r["items"][1]["image"]["mime"], "image/png")
        self.assertNotIn("text", r["items"][1])
        self.assertEqual(len(self.tool("clip.latest", {})[1]["items"]), 3)
        self.assertEqual(self.tool("clip.latest", {"limit": "abc"})[0], 400)
        self.assertEqual(len(self.tool("clip.latest", {"limit": 999})[1]["items"]), 3)
        tools = self.js("GET", "/api/agent/plugins/tools", auth=False, xwb=False, agent=self.atok)[1]
        names = json.dumps(tools, ensure_ascii=False)
        self.assertIn("clip.latest", names)
        self.assertIn("clip.push", names)

    def test_push_needs_grant(self):
        """原「Agent 发剪贴板要授权所有 Agent」→ 2026-12-02 二期：不用授权（能撤销，直接发）；总开关关着时进待确认，不发。"""
        from wbcore import agent_confirm
        with self.fake_push():
            agent_confirm.set_direct(False)
            st, r = self.tool("clip.push", {"text": "Agent 的结果"})
            self.assertEqual(st, 202, r)
            self.assertEqual(self.items(), [])
            agent_confirm.decide(r["confirm_id"], "deny")
            agent_confirm.set_direct(True)
            st, r = self.js("POST", "/api/capabilities/grants", {"op": "grant", "caller": "agent:*", "capability": "clip.push"})
            self.assertEqual(st, 410, r)
            st, r = self.tool("clip.push", {"text": "Agent 的结果"})
            self.assertEqual(st, 200, r)
            it = self.items()[0]
            self.assertEqual(it["text"], "Agent 的结果")
            self.assertTrue(it["device"].startswith("Agent · "))
            self.assertTrue(self.push_ev.wait(5), "Agent 发的也推送")
            self.assertIsNone(self.pushes[0][6])
            self.assertEqual(self.tool("clip.push", {"text": " "})[0], 400)
            self.assertEqual(self.tool("clip.push", {})[0], 400)
            code, out = caps.call("agent:" + self.aid, "clip.push", {"text": "字" * 30000})   # > 64KB UTF-8
            self.assertEqual(code, 413, out)
        # 别的包调一律 403 cross_write；内核放行
        self.assertEqual(caps.call("pack:mindmap", "clip.push", {"text": "x"})[1]["error"], "cross_write")
        self.assertEqual(caps.call("core", "clip.push", {"text": "内核"})[0], 200)
        caps_list = {c["name"]: c for c in caps.api_list()["capabilities"]}
        self.assertTrue(caps_list["clip.push"]["rule_action"])
        self.assertTrue(caps_list["clip.push"]["undoable"])
        self.assertNotIn("agent_grant", caps_list["clip.push"])


class EventTest(ClipBase):
    def setUp(self):
        super().setUp()
        events.stop()
        events.clear()
        for f in glob.glob(os.path.join(_WB_TEST_STATE, "data", "rules.json*")):
            os.remove(f)
        rules._cache.update(sig=None, rules=[])

    def tearDown(self):
        events.stop()
        events.clear()
        for f in glob.glob(os.path.join(_WB_TEST_STATE, "data", "rules.json*")):
            os.remove(f)
        rules._cache.update(sig=None, rules=[])

    def test_clip_added_triggers_rule_and_push_as_action(self):
        ev = events.get("clip.added")
        self.assertEqual(ev["provider"], "files")
        r = rules.create({"name": "手机来的转一条", "event": "clip.added",
                          "conditions": [{"field": "device", "op": "==", "value": "iPhone"}, {"field": "kind", "op": "==", "value": "text"}],
                          "actions": [{"capability": "clip.push", "args": {"text": "收到：{{payload.text}}"}}], "cooldown": 0, "hourly_limit": 30})
        rid = r["id"] if isinstance(r, dict) and "id" in r else r[1]["rule"]["id"] if isinstance(r, tuple) else None
        self.assertTrue(rid, r)
        with self.fake_push():
            self.send_text("报价 7820", ua=UA_IPHONE)
            self.send_text("电脑发的", ua=UA_WIN)          # 条件不满足
            events.process_now()
            its = self.items()
            self.assertEqual(its[0]["text"], "收到：报价 7820")
            self.assertEqual(its[0]["device"], "联动规则")
            self.assertEqual(len(its), 3)
            events.process_now()                            # 联动发的那条 device 不是 iPhone：不会绕圈
            self.assertEqual(len(self.items()), 3)
        runs = events.runs()["runs"]
        self.assertTrue(any(x["capability"] == "clip.push" and x["status"] == "ok" for x in runs), runs)

    def test_emit_payload_and_never_blocks(self):
        got = []
        with patch.object(clipweb.events, "emit", side_effect=lambda *a, **k: got.append((a, k))):
            self.send_text("x" * 800, ua=UA_ANDROID)
            self.send_img(png())
        (src, name, payload), kw = got[0]
        self.assertEqual((src, name), ("pack:files", "clip.added"))
        self.assertEqual(len(payload["text"]), 500)
        self.assertEqual((payload["kind"], payload["device"]), ("text", "Android"))
        self.assertEqual(kw["dedupe_key"], payload["id"])
        self.assertEqual(got[1][0][2]["kind"], "image")
        self.assertEqual(got[1][0][2]["text"], "")
        with patch.object(clipweb.events, "emit", side_effect=RuntimeError("炸了")):
            self.assertEqual(self.send_text("emit 出错不影响保存")[0], 200)


class PageTest(ClipBase):
    def test_page_tabs_and_assets(self):
        from packs.files import views
        st, hd, raw = self.req("GET", "/?mode=files&view=clip&_wb_player_frame=1", xwb=False)
        html = raw.decode("utf-8")
        self.assertEqual(st, 200)
        self.assertIn('data-tab="clip"', html)
        self.assertIn('<section class="fq-clip" id="fqClipView" aria-label="剪贴板">', html)
        self.assertIn('id="fqFilesView" hidden', html)
        self.assertIn("/static/files-clip.js?v=" + views.ASSET_VER, html)
        self.assertIn("/static/files.js?v=" + views.ASSET_VER, html)
        html = self.req("GET", "/?mode=files&view=<x>&_wb_player_frame=1", xwb=False)[2].decode("utf-8")
        self.assertIn('data-tab="files"', html)
        self.assertIn('id="fqClipView" aria-label="剪贴板" hidden', html)
        st, hd, raw = self.req("GET", "/static/files-clip.js", xwb=False)
        self.assertEqual(st, 200)
        src = raw.decode("utf-8")
        self.assertIn("WBC.", src)
        for bad in ("=>", "let ", "const ", "`"):
            self.assertNotIn(bad, src, "ES5：" + bad)
        st, hd, raw = self.req("GET", "/static/files-clip.js", auth=False)
        self.assertNotIn(b"FQClip", raw, "没登录给登录页")


def _chromium():
    return sync_playwright is not None and os.path.exists("/usr/bin/chromium")


@unittest.skipIf(not _chromium(), "需要 playwright 和 chromium")
class ClipBrowserTest(ClipBase):
    def test_desktop_and_mobile(self):
        shots = os.environ.get("CLIP_SHOTS_DIR", "/tmp")
        b64 = base64.b64encode(png(60, 40)).decode("ascii")
        origin = "http://127.0.0.1:%d" % self.port
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            for vw, vh, mobile, theme, shot in ((1280, 860, False, "light", "clip-desktop-light.png"),
                                                (1280, 860, False, "dark", "clip-desktop-dark.png"),
                                                (390, 844, True, "light", "clip-mobile.png")):
                if os.path.isdir(clip.root()):
                    _shutil.rmtree(clip.root())
                ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile,
                                     user_agent=UA_ANDROID if mobile else UA_WIN)
                ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s')}catch(e){}" % theme)
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append("pageerror: " + str(e)))
                pg.on("console", lambda m: errs.append("console: " + m.text) if m.type == "error" else None)
                pg.goto(origin + "/?mode=files&_wb_player_frame=1")
                pg.wait_for_selector("#fqTabs a[data-tab=clip]")
                self.assertFalse(pg.is_visible("#fqClipView"))
                pg.click("#fqTabs a[data-tab=clip]")
                pg.wait_for_selector("#fqClipView:not([hidden]) .fq-empty")
                self.assertIn("view=clip", pg.url)
                self.assertFalse(pg.is_visible("#fqFilesView"))
                # 发送文字
                pg.fill("#fqClipText", "样品 A 今日 7820\n第二行")
                pg.click("#fqClipSend")
                pg.wait_for_selector(".fq-citem .fq-ctxt")
                self.assertEqual(pg.input_value("#fqClipText"), "")
                self.assertIn("7820", pg.inner_text(".fq-citem.latest .fq-ctxt"))
                self.assertIn("Android" if mobile else "Windows", pg.inner_text(".fq-citem.latest .fq-cmeta"))
                # 复制 → 剪贴板里就是这段
                pg.evaluate("navigator.clipboard.writeText('别的')")
                pg.click(".fq-citem.latest [data-act=copy]")
                pg.wait_for_selector(".fq-citem.latest .fq-ccopy.done")
                self.assertEqual(pg.evaluate("navigator.clipboard.readText()"), "样品 A 今日 7820\n第二行")
                # 粘贴并发送（读系统剪贴板）
                pg.evaluate("navigator.clipboard.writeText('从剪贴板读的')")
                pg.click("#fqClipPaste")
                pg.wait_for_function("document.querySelector('.fq-citem.latest .fq-ctxt') && document.querySelector('.fq-citem.latest .fq-ctxt').textContent==='从剪贴板读的'", timeout=8000)
                # 在框里粘贴图片 → 直接发图片
                pg.focus("#fqClipText")
                pg.evaluate("""(b64) => {
                    var bin = atob(b64), u = new Uint8Array(bin.length);
                    for (var i = 0; i < bin.length; i++) { u[i] = bin.charCodeAt(i); }
                    var dt = new DataTransfer();
                    dt.items.add(new File([u], 'image.png', {type: 'image/png'}));
                    document.getElementById('fqClipText').dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true}));
                }""", b64)
                pg.wait_for_selector(".fq-citem.latest .fq-cimg img")
                pg.wait_for_function("document.querySelector('.fq-citem.latest .fq-cimg img').naturalWidth > 0")
                self.assertEqual(pg.input_value("#fqClipText"), "", "图片不会贴成文字")
                self.assertEqual(len(pg.query_selector_all(".fq-citem")), 3)
                # 复制图片（Chromium 支持 ClipboardItem）
                pg.click(".fq-citem.latest [data-act=copy]")
                pg.wait_for_selector(".fq-citem.latest .fq-ccopy.done")
                types = pg.evaluate("navigator.clipboard.read().then(function(it){return it[0].types})")
                self.assertIn("image/png", types)
                over = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                self.assertLessEqual(over, 0, "横向溢出 %s" % vw)
                if mobile:
                    for sel in ("#fqClipSend", "#fqClipPaste", ".fq-citem.latest [data-act=copy]", ".fq-citem.latest [data-act=pin]"):
                        bb = pg.query_selector(sel).bounding_box()
                        self.assertGreaterEqual(bb["height"], 44, sel)
                if theme == "dark":
                    self.assertEqual(pg.evaluate("document.documentElement.getAttribute('data-theme')"), "dark")
                    bg = pg.evaluate("getComputedStyle(document.querySelector('.fq-citem')).backgroundColor")
                    self.assertNotIn("255, 255, 255", bg, "暗色下卡片不是白底")
                pg.wait_for_timeout(300)
                pg.screenshot(path=os.path.join(shots, shot), full_page=False)
                # 置顶
                pg.click(".fq-citem:nth-child(2) [data-act=pin]")
                pg.wait_for_selector(".fq-citem.pinned")
                self.assertTrue(any(x["pinned"] for x in clip.listing()["items"]))
                # 删除
                n = len(pg.query_selector_all(".fq-citem"))
                pg.click(".fq-citem.latest [data-act=del]")
                pg.wait_for_function("document.querySelectorAll('.fq-citem').length === %d" % (n - 1))
                # 另一台设备发来的：轮询收到
                clip.add_text("另一台设备发的", "iPhone")
                pg.wait_for_function("document.querySelector('.fq-citem.latest .fq-ctxt') && document.querySelector('.fq-citem.latest .fq-ctxt').textContent==='另一台设备发的'", timeout=12000)
                # 切回文件分段，快传照常
                pg.click("#fqTabs a[data-tab=files]")
                pg.wait_for_selector("#fqFilesView:not([hidden])")
                self.assertNotIn("view=clip", pg.url)
                self.assertEqual(errs, [], errs)
                ctx.close()
            br.close()


if __name__ == "__main__":
    unittest.main()
