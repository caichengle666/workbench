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
import http.client
import json
import os
import re
import socket
import stat
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import quote, urlparse

import app
from wbcore import chat as chat_mod
from wbcore import config as app_config
from wbcore.plugins import packs as ext_module
from wbcore.plugins import handoff as handoff_mod
from wbcore import views_assets, webpush
from wbcore.plugins import page as pluginui
from packs.files import core, pack as files_pack

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class FilesBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = "files-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.pack_state_patch = patch.object(ext_module, "_packs_state", return_value={"files": True, "mindmap": True})
        cls.pack_state_patch.start()
        ext_module._enabled_cache["map"] = None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port
        toks = app.agent_tokens()
        cls.aid = chat_mod.CHAT_AGENTS[0][0]
        cls.aid2 = chat_mod.CHAT_AGENTS[1][0]
        cls.atok, cls.atok2 = toks[cls.aid], toks[cls.aid2]
        # 本测试会往 Agent 会话里发「交给 Agent」消息：结束后还原，免得别的测试以为 Agent 有未回复消息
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
        cls.thread.join(timeout=2)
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
        cls.pack_state_patch.stop()
        ext_module._enabled_cache["map"] = None

    def setUp(self):
        shutil_root = core.root()
        if os.path.isdir(shutil_root):
            for sub in ("blobs", "meta", "tmp", "thumbs"):
                d = os.path.join(shutil_root, sub)
                if os.path.isdir(d):
                    for n in os.listdir(d):
                        os.remove(os.path.join(d, n))

    # ---- helpers ----
    def req(self, method, path, body=None, headers=None, auth=True, xwb=True, agent=None):
        h = {"Connection": "close"}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if agent:
            h["Authorization"] = "Bearer " + agent
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h["Content-Type"] = "application/json"
        if method == "POST" and xwb:
            h["X-WB"] = "1"
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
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

    def upload(self, name, data, chunk=None):
        st, r = self.js("POST", "/api/files/upload/init", {"name": name, "size": len(data)})
        self.assertEqual(st, 200, r)
        uid, off = r["uid"], 0
        step = chunk or len(data)
        out = None
        while off < len(data):
            part = data[off:off + step]
            st, out = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=%d" % (uid, off), part,
                              headers={"Content-Type": "application/octet-stream"})
            self.assertEqual(st, 200, out)
            off += len(part)
        self.assertTrue(out["done"])
        return out["item"]

    def tool(self, action, params, tok=None):
        return self.js("POST", "/api/agent/plugins/call", {"plugin": "files", "action": action, "params": params},
                       auth=False, xwb=False, agent=tok or self.atok)


class FileNameTest(FilesBase):
    def test_clean_name_traversal_control_length(self):
        self.assertEqual(core.clean_name("../../etc/passwd"), "passwd")
        self.assertEqual(core.clean_name("..\\..\\windows\\a.txt"), "a.txt")
        self.assertEqual(core.clean_name("/abs/x.pdf"), "x.pdf")
        self.assertEqual(core.clean_name(".."), "未命名")
        self.assertEqual(core.clean_name(""), "未命名")
        self.assertEqual(core.clean_name("a\x00b\x1f\u202ec.txt"), "abc.txt")
        self.assertEqual(core.clean_name('a<b>:"c|?*.txt'), "a_b___c___.txt")
        self.assertEqual(core.clean_name("CON.txt"), "_CON.txt")
        self.assertEqual(core.clean_name(".hidden"), "hidden")
        long = core.clean_name("长" * 500 + ".docx")
        self.assertLessEqual(len(long), core.NAME_MAX)
        self.assertTrue(long.endswith(".docx"))
        self.assertLessEqual(len(long.encode("utf-8")), 245)

    def test_upload_traversal_name_stays_in_store(self):
        item = self.upload("../../../../tmp/evil.txt", b"hello")
        self.assertEqual(item["name"], "evil.txt")
        self.assertTrue(os.path.isfile(core.blob_path(item["id"])))
        self.assertFalse(os.path.exists("/tmp/evil.txt") and open("/tmp/evil.txt", "rb").read() == b"hello")
        self.assertEqual(sorted(os.listdir(os.path.join(core.root(), "blobs"))), [item["id"]])

    def test_same_name_gets_suffix(self):
        a = self.upload("报价.xlsx", b"1")
        b = self.upload("报价.xlsx", b"2")
        c = self.upload("报价.XLSX", b"3")
        self.assertEqual(a["name"], "报价.xlsx")
        self.assertEqual(b["name"], "报价 (2).xlsx")
        self.assertEqual(c["name"], "报价 (3).xlsx")

    def test_concurrent_same_name_uploads(self):
        names, errs = [], []

        def go(data):
            try:
                names.append(self.upload("同名.txt", data, chunk=3)["name"])
            except Exception as e:   # pragma: no cover
                errs.append(e)
        ts = [threading.Thread(target=go, args=(("内容%d" % i).encode() * 5,)) for i in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(errs, [])
        self.assertEqual(len(set(names)), 4, names)
        self.assertIn("同名.txt", names)


class UploadLimitTest(FilesBase):
    def test_empty_file_rejected(self):
        st, r = self.js("POST", "/api/files/upload/init", {"name": "空.txt", "size": 0})
        self.assertEqual(st, 400)
        self.assertIn("空", r["msg"])
        st, r = self.js("POST", "/api/files/upload/init", {"name": "x.txt", "size": "abc"})
        self.assertEqual(st, 400)
        st, r = self.js("POST", "/api/files/upload/init", {"name": "", "size": 5})
        self.assertEqual(st, 400)

    def test_over_limit(self):
        with patch.object(core, "max_bytes", return_value=10):
            st, r = self.js("POST", "/api/files/upload/init", {"name": "big.bin", "size": 11})
            self.assertEqual(st, 413)
            self.assertIn("太大", r["msg"])
        st, r = self.js("POST", "/api/files/upload/init", {"name": "x.bin", "size": 4})
        uid = r["uid"]
        st, r = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=0" % uid, b"12345")
        self.assertEqual(st, 400)
        self.assertIn("比文件大小还多", r["msg"])
        # 默认上限 200MB：Content-Length 超过单块上限直接拒绝、不读请求体
        st, r = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=0" % uid, b"", headers={"Content-Length": str(core.CHUNK_MAX + 1)})
        self.assertEqual(st, 400)

    def test_setting_limits_are_clamped(self):
        with patch.object(ext_module, "setting", return_value=999999.0):
            self.assertEqual(core.setting("files_max_mb"), 4096)
        with patch.object(ext_module, "setting", return_value=-5.0):
            self.assertEqual(core.setting("files_keep_days"), 1)
        with patch.object(ext_module, "setting", return_value=float("nan")):
            self.assertEqual(core.setting("files_keep_days"), 7)
        self.assertEqual(core.max_bytes(), 200 * 1024 * 1024)

    def test_disk_full(self):
        with patch.object(core, "disk_free", return_value=500 * 1024 * 1024):
            st, r = self.js("POST", "/api/files/upload/init", {"name": "a.bin", "size": 10})
            self.assertEqual(st, 507)
            self.assertIn("磁盘空间不够", r["msg"])
        st, r = self.js("POST", "/api/files/upload/init", {"name": "a.bin", "size": 10})
        uid = r["uid"]
        with patch.object(core, "disk_free", return_value=0):
            st, r = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=0" % uid, b"0123456789")
            self.assertEqual(st, 507)
        with patch.object(core, "disk_free", side_effect=OSError("x")):
            st, r = self.js("POST", "/api/files/upload/init", {"name": "a.bin", "size": 10})
            self.assertEqual(st, 507)

    def test_resume_after_interrupted_chunk_and_offset_mismatch(self):
        st, r = self.js("POST", "/api/files/upload/init", {"name": "续传.bin", "size": 10})
        uid = r["uid"]
        st, r = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=0" % uid, b"01234")
        self.assertEqual(r["received"], 5)
        # 断线：声明 5 字节只发 2 字节就关连接
        s = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        s.sendall(("POST /api/files/upload/chunk?uid=%s&offset=5 HTTP/1.1\r\nHost: x\r\nCookie: wb_sess=%s\r\nX-WB: 1\r\n"
                   "Content-Length: 5\r\n\r\n56" % (uid, self.token)).encode())
        s.shutdown(socket.SHUT_WR)
        try:
            s.recv(4096)
        except OSError:
            pass
        s.close()
        for _ in range(50):
            if os.path.getsize(os.path.join(core.root(), "tmp", uid + ".part")) == 5:
                break
            time.sleep(0.05)
        st, r = self.js("GET", "/api/files/upload/status?uid=" + uid)
        self.assertEqual(r["received"], 5)
        st, r = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=0" % uid, b"xxxxx")
        self.assertEqual(st, 409)
        self.assertEqual(r["received"], 5)
        st, r = self.js("POST", "/api/files/upload/chunk?uid=%s&offset=5" % uid, b"56789")
        self.assertTrue(r["done"])
        with open(core.blob_path(r["item"]["id"]), "rb") as f:
            self.assertEqual(f.read(), b"0123456789")
        st, r2 = self.js("GET", "/api/files/upload/status?uid=" + uid)
        self.assertTrue(r2["done"])
        self.assertEqual(r2["item"]["id"], r["item"]["id"])

    def test_cancel_removes_parts_and_cleanup_removes_stale(self):
        st, r = self.js("POST", "/api/files/upload/init", {"name": "c.bin", "size": 10})
        uid = r["uid"]
        st, r = self.js("POST", "/api/files/upload/cancel", {"uid": uid})
        self.assertEqual(st, 200)
        self.assertFalse(os.path.exists(os.path.join(core.root(), "tmp", uid + ".part")))
        st, r = self.js("POST", "/api/files/upload/init", {"name": "d.bin", "size": 10})
        uid = r["uid"]
        res = core.cleanup(now=time.time() + core.TMP_IDLE + 10)
        self.assertGreaterEqual(res["tmp"], 2)
        self.assertEqual(os.listdir(os.path.join(core.root(), "tmp")), [])
        st, r = self.js("GET", "/api/files/upload/status?uid=" + uid)
        self.assertEqual(st, 404)


class DownloadTest(FilesBase):
    def test_range_variants(self):
        data = bytes(range(256)) * 4   # 1024 字节
        f = self.upload("视频.mp4", data)
        p = "/api/files/raw?id=" + f["id"]
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=0-9"})
        self.assertEqual((st, raw, hd["content-range"]), (206, data[:10], "bytes 0-9/1024"))
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=1000-"})
        self.assertEqual((st, raw), (206, data[1000:]))
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=-24"})
        self.assertEqual((st, raw, hd["content-range"]), (206, data[-24:], "bytes 1000-1023/1024"))
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=1000-99999"})
        self.assertEqual((st, len(raw)), (206, 24))
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=1024-"})
        self.assertEqual((st, hd["content-range"]), (416, "bytes */1024"))
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=-0"})
        self.assertEqual(st, 416)
        for bad in ("bytes=abc", "items=0-1", "bytes=5-2", "bytes=0-1,3-4", "bytes=", "bytes=-", "bytes=99999999999999999999-"):
            st, hd, raw = self.req("GET", p, headers={"Range": bad})
            self.assertEqual((st, len(raw)), (200, 1024), bad)
            self.assertEqual(hd["accept-ranges"], "bytes")
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=0-1", "If-Range": '"other"'})
        self.assertEqual(st, 200)
        st, hd0, raw = self.req("GET", p)
        st, hd, raw = self.req("GET", p, headers={"Range": "bytes=0-1", "If-Range": hd0["etag"]})
        self.assertEqual(st, 206)
        st, hd, raw = self.req("GET", p, headers={"If-None-Match": hd0["etag"]})
        self.assertEqual(st, 304)
        self.assertEqual(core.parse_range("bytes = 0-1", 10), None)
        self.assertEqual(core.parse_range("bytes=0 - 1", 10), (0, 1))

    def test_chinese_filename_download(self):
        f = self.upload("季度报价单 2026.xlsx", b"PK\x03\x04xx")
        st, hd, raw = self.req("GET", "/api/files/raw?id=%s&dl=1" % f["id"])
        self.assertEqual(st, 200)
        cd = hd["content-disposition"]
        self.assertTrue(cd.startswith("attachment;"))
        self.assertIn("filename*=UTF-8''" + quote("季度报价单 2026.xlsx", safe=""), cd)
        self.assertRegex(cd, r'filename="[ -~]+"')
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        # 非白名单类型即便不带 dl=1 也按附件
        st, hd, raw = self.req("GET", "/api/files/raw?id=%s" % f["id"])
        self.assertTrue(hd["content-disposition"].startswith("attachment;"))

    def test_html_svg_xml_always_attachment(self):
        for name, body in (("x.html", b"<script>alert(1)</script>"), ("y.svg", b"<svg onload=alert(1)>"),
                           ("z.xml", b"<?xml version='1.0'?><a/>"), ("w.htm", b"<b>")):
            f = self.upload(name, body)
            self.assertEqual(f["kind"], "none")
            for q in ("", "&dl=1"):
                st, hd, raw = self.req("GET", "/api/files/raw?id=%s%s" % (f["id"], q))
                self.assertEqual(st, 200)
                self.assertTrue(hd["content-disposition"].startswith("attachment;"), name)
                self.assertEqual(hd["content-type"], "application/octet-stream")
                self.assertEqual(hd["x-content-type-options"], "nosniff")
                self.assertIn("sandbox", hd["content-security-policy"])

    def test_inline_whitelist(self):
        png = self.upload("图.png", b"\x89PNG\r\n\x1a\nxxxx")
        st, hd, raw = self.req("GET", "/api/files/raw?id=" + png["id"])
        self.assertTrue(hd["content-disposition"].startswith("inline;"))
        self.assertEqual(hd["content-type"], "image/png")
        self.assertIn("sandbox", hd["content-security-policy"])
        pdf = self.upload("a.pdf", b"%PDF-1.4")
        st, hd, raw = self.req("GET", "/api/files/raw?id=" + pdf["id"])
        self.assertTrue(hd["content-disposition"].startswith("inline;"))
        self.assertNotIn("content-security-policy", hd)
        txt = self.upload("说明.txt", "你好，世界".encode("gb18030"))
        st, hd, raw = self.req("GET", "/api/files/raw?id=" + txt["id"])
        self.assertEqual(hd["content-type"], "text/plain; charset=gb18030")
        st, r = self.js("GET", "/api/files/text?id=" + txt["id"])
        self.assertEqual((r["text"], r["encoding"]), ("你好，世界", "gb18030"))
        st, hd, raw = self.req("GET", "/api/files/raw?id=" + "0" * 32)
        self.assertEqual(st, 404)
        st, hd, raw = self.req("GET", "/api/files/raw?id=../../auth.json")
        self.assertEqual(st, 404)

    def test_text_decoding(self):
        self.assertEqual(core.decode_text("中文".encode("utf-8") + "字".encode("utf-8")[:2])[0], "中文")
        self.assertEqual(core.decode_text(b"\xef\xbb\xbfabc"), ("abc", "utf-8-sig"))
        self.assertEqual(core.decode_text("表格".encode("utf-16")), ("表格", "utf-16"))
        self.assertEqual(core.decode_text("abc".encode("utf-16-le"))[1], "utf-16-le")
        with self.assertRaises(ValueError):
            core.decode_text(b"\x00\x01\x02\x03binary\x00\x00\xff")

    def test_thumb_and_list_search(self):
        a = self.upload("红色.png", b"\x89PNG\r\n\x1a\nnot-really")
        self.upload("合同.docx", b"PK..")
        st, hd, raw = self.req("GET", "/api/files/thumb?id=" + a["id"])
        self.assertIn(st, (200, 404))   # 假 PNG：PIL 打不开时用原图（小文件）
        st, r = self.js("GET", "/api/files/list?q=" + quote("合同"))
        self.assertEqual([g["name"] for g in r["items"]], ["合同.docx"])
        st, r = self.js("GET", "/api/files/list?kind=image")
        self.assertEqual([g["name"] for g in r["items"]], ["红色.png"])
        self.assertIn("settings", r)
        self.assertEqual(r["settings"]["max_mb"], 200)


class RetentionTest(FilesBase):
    def test_expiry_and_pin(self):
        a = self.upload("旧.txt", b"a")
        b = self.upload("留.txt", b"b")
        c = self.upload("新.txt", b"c")
        st, r = self.js("POST", "/api/files/pin", {"id": b["id"], "pinned": True})
        self.assertTrue(r["item"]["pinned"])
        self.assertIsNone(r["item"]["expires_at"])
        st, r = self.js("POST", "/api/files/pin", {"id": "f" * 32, "pinned": True})
        self.assertEqual(st, 404)
        later = time.time() + 8 * 86400
        res = core.cleanup(now=later)
        self.assertEqual(res["expired"], 2)
        self.assertIsNone(core.get(a["id"]))
        self.assertIsNone(core.get(c["id"]))
        self.assertIsNotNone(core.get(b["id"]))
        self.assertFalse(os.path.exists(core.blob_path(a["id"])))
        # 取消永久后按上传时间重新计时
        self.js("POST", "/api/files/pin", {"id": b["id"], "pinned": False})
        self.assertEqual(core.cleanup(now=later)["expired"], 1)

    def test_settings_saved_via_plugin_page(self):
        st, r = self.js("POST", "/api/plugin-admin/settings", {"id": "files", "values": {"files_keep_days": "3", "files_max_mb": "abc"}})
        self.assertEqual(st, 400)
        st, r = self.js("POST", "/api/plugin-admin/settings", {"id": "files", "values": {"files_keep_days": "3", "files_max_mb": "50"}})
        self.assertEqual(st, 200, r)
        try:
            self.assertEqual((core.keep_days(), core.max_bytes()), (3, 50 * 1024 * 1024))
            st, r = self.js("GET", "/api/files/list")
            self.assertEqual((r["settings"]["keep_days"], r["settings"]["max_mb"]), (3, 50))
        finally:
            self.js("POST", "/api/plugin-admin/settings", {"id": "files", "values": {"files_keep_days": "", "files_max_mb": ""}})
        self.assertEqual(core.keep_days(), 7)

    def test_days_left_and_keep_days_setting(self):
        f = self.upload("x.txt", b"1")
        m = core.get(f["id"])
        self.assertEqual(core.public(m, now=m["created"] + 1)["days_left"], 7)
        self.assertEqual(core.public(m, now=m["created"] + 6.5 * 86400)["days_left"], 1)
        with patch.object(core, "keep_days", return_value=1):
            self.assertEqual(core.cleanup(now=m["created"] + 86400 + 1)["expired"], 1)

    def test_delete_frees_disk_and_orphans(self):
        f = self.upload("d.bin", b"x" * 1000)
        st, r = self.js("POST", "/api/files/delete", {"ids": [f["id"], "0" * 32, "bad"]})
        self.assertEqual((r["deleted"], r["missing"], r["freed"]), (1, 2, 1000))
        self.assertFalse(os.path.exists(core.blob_path(f["id"])))
        st, r = self.js("POST", "/api/files/delete", {"ids": []})
        self.assertEqual(st, 400)
        orphan = core.blob_path("a" * 32)
        with open(orphan, "wb") as fh:
            fh.write(b"zz")
        self.assertEqual(core.cleanup(now=time.time() + 2 * 86400)["orphans"], 1)
        self.assertFalse(os.path.exists(orphan))


class SignedLinkTest(FilesBase):
    def test_signed_link(self):
        f = self.upload("签名.bin", b"0123456789")
        exp, qs = core.signed_query(f["id"], 60)
        st, hd, raw = self.req("GET", "/api/files/signed?" + qs, auth=False)
        self.assertEqual((st, raw), (200, b"0123456789"))
        self.assertTrue(hd["content-disposition"].startswith("attachment"))
        st, hd, raw = self.req("GET", "/api/files/signed?" + qs, auth=False, headers={"Range": "bytes=2-3"})
        self.assertEqual((st, raw), (206, b"23"))
        bad_sig = re.sub(r"sig=([0-9a-f])", lambda m: "sig=" + ("0" if m.group(1) != "0" else "1"), qs)
        st, r = self.js("GET", "/api/files/signed?" + bad_sig, auth=False)
        self.assertEqual(st, 403)
        st, r = self.js("GET", "/api/files/signed?" + qs.replace("exp=%d" % exp, "exp=%d" % (exp + 100)), auth=False)
        self.assertEqual(st, 403)
        other = self.upload("另一个.bin", b"x")
        st, r = self.js("GET", "/api/files/signed?" + qs.replace(f["id"], other["id"]), auth=False)
        self.assertEqual(st, 403)
        exp2, qs2 = core.signed_query(f["id"], 60, now=time.time() - 3600)
        st, r = self.js("GET", "/api/files/signed?" + qs2, auth=False)
        self.assertEqual(st, 403)
        self.assertIn("过期", r["msg"])
        for junk in ("", "id=x", "id=%s&exp=abc&sig=zz" % f["id"]):
            st, r = self.js("GET", "/api/files/signed?" + junk, auth=False)
            self.assertEqual(st, 403)
        self.assertEqual(core.verify(f["id"], str(int(time.time()) + 30 * 86400), core.sign(f["id"], int(time.time()) + 30 * 86400)), "链接不对")
        core.delete(f["id"])
        st, r = self.js("GET", "/api/files/signed?" + qs, auth=False)
        self.assertEqual(st, 404)
        key = os.path.join(core.root(), "sign.key")
        self.assertEqual(stat.S_IMODE(os.stat(key).st_mode), 0o600)


class AuthTest(FilesBase):
    def test_requires_login_and_xwb(self):
        f = self.upload("a.txt", b"a")
        for p in ("/api/files/list", "/api/files/raw?id=" + f["id"], "/api/files/text?id=" + f["id"],
                  "/api/files/thumb?id=" + f["id"], "/api/files/upload/status?uid=" + "a" * 32, "/static/files.js"):
            st, hd, raw = self.req("GET", p, auth=False)
            self.assertIn(st, (401, 200), p)
            if p.startswith("/api/"):
                self.assertEqual(st, 401, p)
            else:
                self.assertIn(b"<", raw[:200])   # 登录页
        for p, body in (("/api/files/upload/init", {"name": "a", "size": 1}), ("/api/files/delete", {"ids": [f["id"]]}),
                        ("/api/files/pin", {"id": f["id"], "pinned": True}), ("/api/handoff", {})):
            st, _, _ = self.req("POST", p, body, auth=False)
            self.assertEqual(st, 401, p)
            st, _, _ = self.req("POST", p, body, xwb=False)
            self.assertEqual(st, 403, p)
        st, _, _ = self.req("POST", "/api/files/upload/chunk?uid=x&offset=0", b"abc", auth=False)
        self.assertEqual(st, 401)
        st, _, _ = self.req("POST", "/api/files/upload/chunk?uid=x&offset=0", b"abc", xwb=False)
        self.assertEqual(st, 403)
        st, _, _ = self.req("POST", "/api/files/upload/chunk?uid=x&offset=0", b"abc", headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _, _ = self.req("GET", "/api/agent/files/raw?id=" + f["id"], auth=False)
        self.assertEqual(st, 401)
        st, _, _ = self.req("POST", "/api/agent/files/version?id=" + f["id"], b"x", auth=False, xwb=False)
        self.assertEqual(st, 401)
        self.assertIsNotNone(core.get(f["id"]))

    def test_disabled_pack_has_no_routes(self):
        with patch.object(ext_module, "_packs_state", return_value={"files": False}):
            ext_module._enabled_cache["map"] = None
            st, _, _ = self.req("GET", "/api/files/list")
            self.assertEqual(st, 404)
            st, _, _ = self.req("GET", "/api/files/signed?id=x", auth=False)
            self.assertNotEqual(st, 200)
        ext_module._enabled_cache["map"] = None


class AgentToolTest(FilesBase):
    def handoff(self, f, conv=None, text="分析这个表"):
        return self.js("POST", "/api/handoff", {"plugin": "files", "agent": conv or self.aid, "text": text,
                                                 "objects": [{"type": "file", "id": f["id"], "name": "随便"}]})

    def test_tools_listed(self):
        st, r = self.js("GET", "/api/agent/plugins/tools", auth=False, agent=self.atok)
        names = {(t["plugin"], t["action"]) for t in r["tools"]}
        for a in ("list", "info", "read_text", "download_url", "save_version"):
            self.assertIn(("files", a), names)

    def test_bad_params(self):
        f = self.upload("a.csv", b"a,b\n1,2\n")
        bin_ = self.upload("b.bin", b"\x00\x01")
        cases = [("info", {}, 400), ("info", {"id": "xyz"}, 400), ("info", {"id": "0" * 32}, 404),
                 ("read_text", {"id": bin_["id"]}, 400), ("read_text", {"id": f["id"], "max_chars": "abc"}, 400),
                 ("read_text", {"id": f["id"], "max_chars": [1]}, 400), ("read_text", {"id": "0" * 32}, 404),
                 ("download_url", {"id": f["id"], "ttl": "x"}, 400), ("download_url", {"id": "0" * 32}, 404),
                 ("list", {"q": 5}, 400), ("list", {"limit": "x"}, 400),
                 ("save_version", {"id": f["id"]}, 400), ("save_version", {"id": f["id"], "text": "a", "base64": "YQ=="}, 400),
                 ("save_version", {"id": f["id"], "base64": "@@@"}, 400), ("save_version", {"id": f["id"], "text": 5}, 400),
                 ("save_version", {"id": f["id"], "text": "a", "name": ["x"]}, 400),
                 ("save_version", {"id": "0" * 32, "text": "x"}, 404)]   # 2026-12-02 二期：没交给它的也能写回（原来 403），见 test_agent_grant_allows_any_file
        for action, params, code in cases:
            st, r = self.tool(action, params)
            self.assertEqual(st, code, (action, params, r))
            self.assertFalse(r.get("ok"), (action, params))
        st, r = self.js("POST", "/api/agent/plugins/call", {"plugin": "files", "action": "nope", "params": {}}, auth=False, xwb=False, agent=self.atok)
        self.assertEqual(st, 404)
        st, r = self.tool("list", {})
        self.assertEqual(st, 200)
        self.assertEqual(len(r["files"]), 2)
        st, r = self.tool("read_text", {"id": f["id"], "max_chars": 3})
        self.assertEqual((r["text"], r["truncated"]), ("a,b", True))
        st, r = self.tool("download_url", {"id": f["id"], "ttl": 10})
        self.assertGreaterEqual(r["expires_at"] - time.time(), 50)   # 最少 60 秒
        st, hd, raw = self.req("GET", urlparse(r["url"]).path + "?" + urlparse(r["url"]).query, auth=False)
        self.assertEqual(raw, b"a,b\n1,2\n")

    def test_handoff_then_save_version_and_notify(self):
        f = self.upload("合同.docx", b"PK-original")
        st, r = self.handoff(f, text="把第 3 条改成：付款 30 天")
        self.assertEqual(st, 200, r)
        msgs = chat_mod.chat_load(self.aid)
        last = msgs[-1]
        self.assertEqual(last["from"], "user")
        for s in ("【交给 Agent · 文件快传】", "把第 3 条改成：付款 30 天", f["id"], "合同.docx", "11 B",
                  "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "files.download_url",
                  "files.save_version", "/api/agent/files/version", "/api/files/signed?id=" + f["id"]):
            self.assertIn(s, last["text"])
        self.assertNotIn("随便", last["text"])   # 名称以服务端为准
        # 签名链接可直接下
        url = re.search(r"(/api/files/signed\?\S+)", last["text"]).group(1)
        st, hd, raw = self.req("GET", url, auth=False)
        self.assertEqual(raw, b"PK-original")
        # 别的 Agent 能不能写回：2026-12-02 二期起能（原来 403），放到最后测，见下
        # 交给的 Agent 写回 base64
        st, r = self.tool("save_version", {"id": f["id"], "base64": base64.b64encode(b"PK-v2").decode(), "note": "改了第 3 条"})
        self.assertEqual(st, 200, r)
        v2 = r["file"]
        self.assertEqual((v2["v"], v2["name"], v2["note"], v2["by"]), (2, "合同 v2.docx", "改了第 3 条", self.aid))
        st, lst = self.js("GET", "/api/files/list")
        g = lst["items"][0]
        self.assertEqual((g["id"], [v["id"] for v in g["versions"]]), (f["id"], [v2["id"]]))
        self.assertEqual(g["versions"][0]["by_name"], chat_mod.CHAT_AGENTS[0][1])
        note = chat_mod.chat_load(self.aid)[-1]
        self.assertEqual(note["from"], "工作台")
        self.assertIn("v2", note["text"])
        self.assertIn("改了第 3 条", note["text"])
        self.assertIn("/?mode=files&id=" + v2["id"], note["text"])
        push = webpush.build_chat_push(self.aid, [note], {"notify": True, "agent": True})
        self.assertIsNotNone(push)
        self.assertIn("文件快传", push[0])
        # 二进制写回（流式）
        body = b"\x00\x01binary-v3"
        st, r = self.js("POST", "/api/agent/files/version?id=%s&name=%s&note=%s" % (f["id"], quote("合同-终版.docx"), quote("终版")),
                        body, auth=False, xwb=False, agent=self.atok)
        self.assertEqual(st, 200, r)
        self.assertEqual((r["item"]["v"], r["item"]["name"]), (3, "合同-终版.docx"))
        with open(core.blob_path(r["item"]["id"]), "rb") as fh:
            self.assertEqual(fh.read(), body)
        st, hd, raw = self.req("GET", "/api/agent/files/raw?id=" + r["item"]["id"], auth=False, agent=self.atok)
        self.assertEqual(raw, body)
        # 写回也受上限和磁盘约束
        with patch.object(core, "max_bytes", return_value=3):
            st, r = self.tool("save_version", {"id": f["id"], "text": "long text"})
            self.assertEqual(st, 413)
            st, r = self.js("POST", "/api/agent/files/version?id=" + f["id"], b"12345", auth=False, xwb=False, agent=self.atok)
            self.assertEqual(st, 413)
        with patch.object(core, "disk_free", return_value=1):
            st, r = self.tool("save_version", {"id": f["id"], "text": "x"})
            self.assertEqual(st, 507)
        st, r = self.js("POST", "/api/agent/files/version?id=" + f["id"], b"", auth=False, xwb=False, agent=self.atok)
        self.assertEqual(st, 400)
        st, r = self.js("POST", "/api/agent/files/version?id=" + f["id"], b"zz", auth=False, xwb=False, agent=self.atok2)
        self.assertEqual(st, 200, r)                       # 没交给它的 Agent 也能写回新版本（原件不动、能撤销）
        st, r = self.tool("info", {"id": f["id"]})
        self.assertEqual(len(r["file"]["versions"]), 4)
        self.assertTrue(r["file"]["can_write"])

    def test_agent_grant_allows_any_file(self):
        """原「所有 Agent → files.save_version 授权后能写回任何文件」→ 2026-12-02 二期：不用授权，任何 Agent 都能写回任何文件的新版本
        （原件不动、新版本能撤销）；总开关关着时能力调用进待确认（202），直通路由 403；授权接口 410。

        版本数：files.info 的 versions 是整组（core.group_members，含原件 v1），所以开关开着写一次后是 2（v1 原件 + v2 Agent 写的）。
        原来这里断言 1 是数错了（把原件漏了），不是代码 bug——关着时的能力调用（202）和直通路由（403）都没写盘，
        下面按「关之前 / 关之后」比对，并核对版本号和作者。"""
        from wbcore import agent_confirm
        f = self.upload("x.md", b"# x")
        st, r = self.tool("save_version", {"id": f["id"], "text": "# y"}, tok=self.atok2)
        self.assertEqual(st, 200, r)
        before = [(v["v"], v["by"]) for v in self.tool("info", {"id": f["id"]})[1]["file"]["versions"]]
        self.assertEqual([x[0] for x in before], [1, 2])         # v1 原件 + v2 Agent 写的
        self.assertNotIn("agent_write", self.js("GET", "/api/files/list")[1]["settings"])
        grant = {"op": "grant", "caller": "agent:*", "capability": "files.save_version"}
        self.assertEqual(self.js("POST", "/api/capabilities/grants", grant)[0], 410)
        agent_confirm.set_direct(False)
        try:
            st, r = self.tool("save_version", {"id": f["id"], "text": "# z"})
            self.assertEqual(st, 202, r)
            st, r = self.js("POST", "/api/agent/files/version?id=" + f["id"], b"zz", auth=False, xwb=False, agent=self.atok)
            self.assertEqual((st, r.get("error")), (403, "needs_confirm"), r)
            self.assertIn("让 Agent 直接动手", r["msg"])
        finally:
            agent_confirm.set_direct(True)
            # 拒掉这里留下的待确认：不然同一进程里后面的浏览器用例一开页面就弹确认窗、挡住点击
            for c in agent_confirm.pending():
                self.assertEqual(agent_confirm.decide(c["id"], "deny")[0], 200)
        st, r = self.tool("info", {"id": f["id"]})
        self.assertEqual([(v["v"], v["by"]) for v in r["file"]["versions"]], before)    # 关着时什么都没写进去

    def test_delete_original_keeps_versions(self):
        f = self.upload("表.csv", b"1")
        self.handoff(f)
        st, v2 = self.tool("save_version", {"id": f["id"], "text": "2", "note": "第二版"})
        st, v3 = self.tool("save_version", {"id": f["id"], "text": "3"})
        st, r = self.js("POST", "/api/files/delete", {"ids": [f["id"]]})
        self.assertEqual(r["deleted"], 1)
        st, lst = self.js("GET", "/api/files/list")
        self.assertEqual(len(lst["items"]), 1)
        g = lst["items"][0]
        self.assertEqual(g["id"], v2["file"]["id"])
        self.assertEqual([v["id"] for v in g["versions"]], [v3["file"]["id"]])
        # 原件删了，版本仍可写回（组里的授权保留），新版本号继续递增
        st, v4 = self.tool("save_version", {"id": v2["file"]["id"], "text": "4"})
        self.assertEqual(v4["file"]["v"], 4)
        st, hd, raw = self.req("GET", "/api/files/raw?id=%s&dl=1" % v3["file"]["id"])
        self.assertEqual(raw, b"3")

    def test_group_handoff_grants_member(self):
        f = self.upload("群.txt", b"g")
        g = {"id": "g-files001", "name": "测试群", "members": [self.aid2], "lead": "", "hop_max": 3}
        with patch.object(chat_mod, "group_get", side_effect=lambda gid: g if gid == g["id"] else None), \
                patch.object(handoff_mod, "chat_conv_ok", side_effect=lambda c: c == g["id"] or c in (self.aid, self.aid2)), \
                patch.object(handoff_mod, "group_route_user", return_value={"to": [self.aid2], "hop": 0}), \
                patch.object(handoff_mod, "chat_append", return_value=1):
            st, r = self.handoff(f, conv=g["id"])
            self.assertEqual(st, 200, r)
            # 群里交给 = 群成员算「交给过」（写回后的通知发到这个群）；2026-12-02 二期起能不能写回不再看这个（can_write 恒真）
            self.assertEqual(files_pack._member_convs(self.aid2, f["id"]), [g["id"]])
            self.assertEqual(files_pack._member_convs(self.aid, f["id"]), [])
            self.assertTrue(files_pack.can_write(self.aid, f["id"]))


class HandoffPlatformTest(FilesBase):
    def test_generic_handoff_validation_and_audit(self):
        f = self.upload("a.txt", b"a")
        base = {"plugin": "files", "agent": self.aid, "text": "看看", "objects": [{"type": "file", "id": f["id"]}]}
        bad = [dict(base, plugin="nope"), dict(base, plugin="erp"), dict(base, agent="ghost"), dict(base, text="  "),
               dict(base, text="x" * 2001), dict(base, objects="x"), dict(base, objects=[{"type": "file", "id": "../x"}]),
               dict(base, objects=[{"type": "FILE!", "id": "1"}]), dict(base, objects=[{"type": "file", "id": "0" * 32}]),
               dict(base, objects=[{"type": "node", "id": f["id"]}]), dict(base, objects=[]),
               dict(base, objects=[{"type": "file", "id": "%032x" % i} for i in range(21)])]
        for p in bad:
            st, r = self.js("POST", "/api/handoff", p)
            self.assertEqual(st, 400, (p, r))
        st, r = self.js("POST", "/api/handoff", [1])
        self.assertEqual(st, 400)
        n0 = len(chat_mod.chat_load(self.aid))
        st, r = self.js("POST", "/api/handoff", base)
        self.assertEqual(st, 200)
        self.assertEqual(len(chat_mod.chat_load(self.aid)), n0 + 1)
        log = os.path.join(app_config.STATE_DIR, "data", "handoff.log")
        with open(log, encoding="utf-8") as fh:
            text = fh.read()
        rows = [json.loads(x) for x in text.splitlines()]
        self.assertEqual(rows[-1]["plugin"], "files")
        self.assertEqual(rows[-1]["objects"], [["file", f["id"]]])
        self.assertEqual(rows[-1]["msg_id"], r["msg_id"])
        self.assertNotIn("sig=", text)

    def test_handoff_for_pack_without_hook(self):
        out = handoff_mod.handoff("mindmap", self.aid, "把这个节点展开",
                                  [{"type": "node", "id": "n1", "name": "  市场\x07分析 ", "summary": "第二层"}])
        self.assertTrue(out["ok"])
        msg = chat_mod.chat_load(self.aid)[-1]["text"]
        self.assertIn("【交给 Agent · 思维导图】", msg)
        self.assertIn("[node] 市场 分析（id: n1） — 第二层", msg)
        with self.assertRaises(ValueError):
            handoff_mod.handoff("mindmap", self.aid, "", [])
        # 停用的插件不能用
        with patch.object(ext_module, "_packs_state", return_value={"files": True, "mindmap": False}):
            ext_module._enabled_cache["map"] = None
            with self.assertRaises(ValueError):
                handoff_mod.handoff("mindmap", self.aid, "x", [])
        ext_module._enabled_cache["map"] = None

    def test_handoff_for_user_page_plugin(self):
        from wbcore.plugins import host as ph
        with patch.object(ph, "plugin_status", side_effect=lambda pid: "on" if pid == "quote_board" else None), \
                patch.dict(ph._REG, {"quote_board": {"manifest": {"name": "报价看板"}}}):
            out = handoff_mod.handoff("quote_board", self.aid, "看看这条报价", [{"type": "row", "id": "r-1", "name": "样品 A"}])
            self.assertTrue(out["ok"])
            self.assertIn("【交给 Agent · 报价看板】", chat_mod.chat_load(self.aid)[-1]["text"])
        with patch.object(ph, "plugin_status", return_value="off"):
            with self.assertRaises(ValueError):
                handoff_mod.handoff("quote_board", self.aid, "x", [])

    def test_frontend_component_wired(self):
        st, hd, raw = self.req("GET", "/static/wb-handoff.js?v=" + views_assets.WB_HANDOFF_VER, auth=False)
        self.assertEqual(st, 200)
        self.assertIn(b"window.WBHandoff", raw)
        self.assertIn(b"/api/handoff", raw)
        self.assertIn('var HV="%s"' % views_assets.WB_HANDOFF_VER, pluginui.SDK_JS)
        self.assertIn("askAgent:askAgent", pluginui.SDK_JS)
        st, hd, raw = self.req("GET", "/?mode=files&_wb_player_frame=1")
        html = raw.decode("utf-8")
        self.assertIn(views_assets.WB_HANDOFF_TAG, html)
        self.assertIn(views_assets.WB_POP_TAG, html)
        self.assertIn('accept="image/*" capture="environment"', html)
        self.assertIn("/static/files.js?v=", html)
        st, hd, raw = self.req("GET", "/?mode=files&id=" + "a" * 32 + "&_wb_player_frame=1")
        self.assertIn('data-focus="' + "a" * 32 + '"', raw.decode("utf-8"))
        st, hd, raw = self.req("GET", "/?mode=files&id=%22%3E%3Cscript%3E&_wb_player_frame=1")
        self.assertNotIn("<script>\"", raw.decode("utf-8"))
        self.assertIn('data-focus=""', raw.decode("utf-8"))


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 playwright 和 chromium")
class FilesBrowserTest(FilesBase):
    def test_desktop_and_mobile_flow(self):
        shots = os.environ.get("FILES_SHOTS_DIR")
        tmp = _tempfile.mkdtemp(prefix="fq-up-")
        paths = []
        for name, data in (("季度报表.csv", "品名,价格\n样品 A,7800\n".encode("utf-8")), ("说明.txt", "你好".encode("utf-8"))):
            p = os.path.join(tmp, name)
            with open(p, "wb") as fh:
                fh.write(data)
            paths.append(p)
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            for vw, vh, mobile in ((1280, 860, False), (390, 844, True)):
                ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto("http://127.0.0.1:%d/?mode=files&_wb_player_frame=1" % self.port)
                pg.wait_for_selector(".fq-empty, .fq-item")
                pg.set_input_files("#fqInput", paths)
                pg.wait_for_function("document.querySelectorAll('.fq-item').length>=2", timeout=10000)
                over = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                self.assertLessEqual(over, 0, "横向溢出 %s" % vw)
                pg.click(".fq-item .fq-name >> text=说明")
                pg.wait_for_selector("#fqPvMask.open .fq-pv-text")
                self.assertEqual(pg.inner_text(".fq-pv-text"), "你好")
                pg.click("#fqPvMask [data-close]")
                pg.wait_for_function("!document.getElementById('fqPvMask').classList.contains('open')")
                pg.click(".fq-item:has-text('季度报表') [data-act=ask]")
                pg.wait_for_selector("#wbhMask.open .wbh-chip[data-conv]")
                pg.click(".wbh-tpls .wbh-chip >> text=分析这个表")
                pg.click("#wbhSend")
                pg.wait_for_selector(".wbh-msg.ok")
                self.assertIn("分析这个表", chat_mod.chat_load(self.aid)[-1]["text"])
                pg.click("#wbhSend")
                self.assertEqual(errs, [])
                ctx.close()
                for f in core.all_meta():
                    core.delete(f["id"])
            br.close()
        _shutil.rmtree(tmp, True)
        if shots:
            pass


if __name__ == "__main__":
    unittest.main()
