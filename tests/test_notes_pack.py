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
import email.message
import hashlib
import http.client
import json
import os
import re
import struct
import threading
import time
import unittest
import urllib.error
import zlib
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
from wbcore import chat as chat_mod
from wbcore.plugins import packs as ext_module
from wbcore import config as app_config
from packs.notes import core, md, music, public, wechat, views
from packs.notes import pack as notes_pack

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ND_HOST = "nd-secret-host.example.test"
# 和别的测试文件一起跑（discover）时，导入时定下的路径（STATE_DIR 常量）来自第一个导入 app 的测试文件，
# 而 state_path() 每次现读环境变量：各用应用自己的路径，不自己拼
from wbcore import player as _player, work_records as _wr, agent as _agent
P = {"navidrome.json": _player.NAVIDROME_FILE, "work_records.json": _wr.WORK_RECORDS_FILE,
     "public_url.txt": _agent.PUBLIC_URL_FILE}


def spath(name):
    return P.get(name) or app_config.state_path(name)


def png(w, h, color=(200, 30, 30)):
    row = b"\x00" + bytes(color) * w
    raw = row * h

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class FakeResp(object):
    def __init__(self, status, body, headers=None):
        self.status = status
        self.body = body
        self.headers = email.message.Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v
        self.off = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n < 0:
            n = len(self.body) - self.off
        d = self.body[self.off:self.off + n]
        self.off += len(d)
        return d


AUDIO = bytes(range(256)) * 40   # 10240 字节


class FakeNavidrome(object):
    """假的 Navidrome：记录请求过的 URL；down=True 时一律连不上。"""

    def __init__(self):
        self.down = False
        self.calls = []

    def __call__(self, req, timeout=0):
        url = req.full_url
        self.calls.append((url, dict(req.header_items())))
        if self.down:
            raise urllib.error.URLError("down")
        if "/rest/getSong.view" in url:
            return FakeResp(200, json.dumps({"subsonic-response": {"status": "ok", "song": {"id": "s1"}}}).encode(),
                            {"Content-Type": "application/json"})
        if "/rest/stream.view" in url:
            rng = req.get_header("Range")
            if rng:
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng)
                a = int(m.group(1) or 0)
                b = int(m.group(2)) if m.group(2) else len(AUDIO) - 1
                if a >= len(AUDIO):
                    hd = email.message.Message()
                    hd["Content-Range"] = "bytes */%d" % len(AUDIO)
                    raise urllib.error.HTTPError(url, 416, "range", hd, None)
                part = AUDIO[a:b + 1]
                return FakeResp(206, part, {"Content-Type": "audio/mpeg", "Content-Length": str(len(part)),
                                            "Content-Range": "bytes %d-%d/%d" % (a, b, len(AUDIO)), "Accept-Ranges": "bytes"})
            return FakeResp(200, AUDIO, {"Content-Type": "audio/mpeg", "Content-Length": str(len(AUDIO)), "Accept-Ranges": "bytes"})
        if "/rest/getCoverArt.view" in url:
            return FakeResp(200, png(10, 10), {"Content-Type": "image/png"})
        raise urllib.error.URLError("unknown")


class NotesBase(unittest.TestCase):
    PACKS = {"notes": True}

    @classmethod
    def setUpClass(cls):
        cls.token = "notes-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.state = dict(cls.PACKS)
        cls.pack_state_patch = patch.object(ext_module, "_packs_state", side_effect=lambda: cls.state)
        cls.pack_state_patch.start()
        ext_module._enabled_cache["map"] = None
        cls.nd = FakeNavidrome()
        cls.nd_patch = patch.object(music, "_urlopen", cls.nd)
        cls.nd_patch.start()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port
        toks = app.agent_tokens()
        cls.aid = chat_mod.CHAT_AGENTS[0][0]
        cls.aid2 = chat_mod.CHAT_AGENTS[1][0]
        cls.atok, cls.atok2 = toks[cls.aid], toks[cls.aid2]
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
        cls.nd_patch.stop()
        cls.pack_state_patch.stop()
        ext_module._enabled_cache["map"] = None

    def setUp(self):
        self.state.clear()
        self.state.update(self.PACKS)
        ext_module._enabled_cache["map"] = None
        r = core.root()
        if os.path.isdir(r):
            _shutil.rmtree(r)
        for f in ("work_records.json", "navidrome.json", "notes_wx_appid", "notes_wx_secret", "public_url.txt"):
            try:
                os.remove(spath(f))
            except FileNotFoundError:
                pass
        music.forget()
        wechat.reset()
        self.nd.down = False
        del self.nd.calls[:]
        core._creates.clear()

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

    def save(self, **p):
        p.setdefault("cat", "idea")
        st, r = self.js("POST", "/api/jot/save", p)
        self.assertEqual(st, 200, r)
        return r["item"]

    def upload(self, data, owner=""):
        st, r = self.js("POST", "/api/jot/img/upload" + ("?owner=" + owner if owner else ""), data,
                        headers={"Content-Type": "application/octet-stream"})
        return st, r

    def share(self, iid, **kw):
        st, r = self.js("POST", "/api/jot/share", dict({"id": iid, "on": True}, **kw))
        self.assertEqual(st, 200, r)
        return r["item"]["share"]["url"].split("/n/")[1]

    def pub(self, path, headers=None):
        return self.req("GET", path, auth=False, headers=headers)

    def tool(self, action, params, tok=None):
        return self.js("POST", "/api/agent/plugins/call", {"plugin": "notes", "action": action, "params": params},
                       auth=False, xwb=False, agent=tok or self.atok)

    def nav_on(self):
        with open(spath("navidrome.json"), "w") as f:
            json.dump({"url": "https://" + ND_HOST, "username": "u", "password": "pw-secret"}, f)


SONG = {"id": "s1", "title": "晴天", "artist": "某歌手", "album": "专辑", "coverArt": "al-1", "duration": 200}


class MarkdownTest(NotesBase):
    def test_xss_vectors_escaped(self):
        html, _ = md.render('<script>alert(1)</script>\n<img src=x onerror=alert(1)>\n'
                            '[a](javascript:alert(1)) [b](JaVaScRiPt:alert(1)) [c](data:text/html,x) [d](vbscript:x)\n'
                            '![x](/api/jot/img?id=' + "a" * 32 + '" onerror="alert(1))\n'
                            '[ok](https://example.com/?a=1&b=2) [q](https://example.com/"onmouseover=x) <mailto:x@y.z> [m](mailto:a@b.cn)\n'
                            '```\n<script>x</script>\n```\n`<b>`', lambda s: None)
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)            # resolver 不认的图片一律不出 <img>
        self.assertNotIn("onerror=", html.replace("onerror=alert", "").replace("&quot; onerror=&quot;", ""))
        self.assertNotRegex(html, r'href="(?i:javascript|data|vbscript):')
        self.assertIn('href="mailto:a@b.cn"', html)
        self.assertIn('href="https://example.com/?a=1&amp;b=2"', html)
        self.assertNotIn("onmouseover=x\"", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn(' style="', html)        # 公开页 CSP 不允许内联样式属性

    def test_only_resolved_images(self):
        own, other = "a" * 32, "b" * 32
        html, imgs = md.render("![o](/api/jot/img?id=%s) ![x](/api/jot/img?id=%s) ![e](https://evil.example/x.png)" % (own, other),
                               lambda s: "/ok" if s.endswith(own) else None)
        self.assertEqual(html.count("<img"), 1)
        self.assertIn('src="/ok"', html)
        self.assertNotIn("evil.example", html.replace("[图片：e]", ""))
        self.assertEqual(len(imgs), 1)

    def test_blocks(self):
        html, _ = md.render("# T\n\n- a\n  - b\n- [x] c\n\n1. x\n2. y\n\n> q\n\n| a | b |\n|:-:|--:|\n| 1 | 2 |\n\n---")
        for frag in ("<h2>T</h2>", "<ul><li>a<ul><li>b</li></ul></li>", "☑", "<ol><li>x</li>", "<blockquote>", 'class="al-c"', "<hr>"):
            self.assertIn(frag, html)

    def test_pathological_input_is_fast(self):
        t0 = time.time()
        md.render("**" * 20000 + "[" * 5000 + "`" * 5000)
        md.render(("*a " * 30000))
        self.assertLess(time.time() - t0, 5)


class PublicPageTest(NotesBase):
    def test_title_and_og_escaped(self):
        evil = '"><script>alert(1)</script><meta x="'
        it = self.save(title=evil, body='摘要 "引号" <b>粗</b> & 符号')
        tok = self.share(it["id"])
        st, hd, raw = self.pub("/n/" + tok)
        self.assertEqual(st, 200)
        page = raw.decode("utf-8")
        self.assertNotIn("<script>alert", page)
        head = page.split("</head>")[0]
        for prop in ("og:title", "og:description", "og:image", "og:url"):
            m = re.search(r'<meta property="%s" content="([^"]*)">' % prop, head)
            self.assertTrue(m, prop)
            self.assertNotIn("<", m.group(1))
        self.assertIn('<meta property="og:type" content="article">', head)
        for ip in ("name", "description", "image"):
            self.assertRegex(head, r'<meta itemprop="%s" content="[^"<]+">' % ip)
        self.assertIn("&quot;&gt;&lt;script&gt;", head)

    def test_headers_noindex_csp_and_no_leak(self):
        it = self.save(title="公开", body="看 [链接](https://example.com)")
        tok = self.share(it["id"])
        st, hd, raw = self.pub("/n/" + tok)
        csp = hd["content-security-policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertIn("noindex", hd["x-robots-tag"])
        self.assertEqual(hd["referrer-policy"], "no-referrer")
        self.assertIn("no-store", hd["cache-control"])
        page = raw.decode("utf-8")
        self.assertIn('name="robots" content="noindex', page)
        self.assertNotIn("/api/", page)
        self.assertNotIn(app_config.app_title(), page)
        self.assertNotIn("res.wx.qq.com", page)   # 没配公众号：完全不加载 SDK
        nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
        for tag in re.findall(r"<(?:script|style)\b[^>]*>", page):
            self.assertIn('nonce="%s"' % nonce, tag)

    def test_bad_closed_tampered_tokens(self):
        it = self.save(title="t", body="b")
        tok = self.share(it["id"])
        self.assertEqual(self.pub("/n/" + tok)[0], 200)
        bad = tok[:-1] + ("A" if tok[-1] != "A" else "B")
        for p in ("/n/" + bad, "/n/short", "/n/" + "x" * 65, "/n/%3Cscript%3E", "/n/" + tok + "/../../api/jot/list",
                  "/n/" + tok + "/nope", "/n/", "/n/" + tok.upper() if tok.upper() != tok else "/n/zz"):
            st, hd, raw = self.pub(p)
            self.assertEqual(st, 404, p)
            self.assertIn("noindex", hd.get("x-robots-tag", ""))
        # 重新生成：旧的 404、新的 200
        tok2 = self.share(it["id"], regen=True)
        self.assertNotEqual(tok, tok2)
        self.assertEqual(self.pub("/n/" + tok)[0], 404)
        self.assertEqual(self.pub("/n/" + tok2)[0], 200)
        # 关闭：404；再打开是新链接
        st, r = self.js("POST", "/api/jot/share", {"id": it["id"], "on": False})
        self.assertFalse(r["item"]["share"]["on"])
        self.assertEqual(self.pub("/n/" + tok2)[0], 404)
        tok3 = self.share(it["id"])
        self.assertNotIn(tok3, (tok, tok2))

    def test_view_counter(self):
        it = self.save(title="t", body="b")
        tok = self.share(it["id"])
        for _ in range(3):
            self.pub("/n/" + tok)
        self.pub("/n/" + tok + "/img/" + "a" * 32)   # 图片/404 不算
        st, r = self.js("GET", "/api/jot/get?id=" + it["id"])
        self.assertEqual(r["item"]["share"]["views"], 3)

    def test_images_scoped_to_note(self):
        a = self.save(title="A", body="a")
        b = self.save(title="B", body="b")
        _, ia = self.upload(png(400, 400), a["id"])
        _, ib = self.upload(png(400, 400), b["id"])
        _, loose = self.upload(png(400, 400))
        self.save(id=a["id"], rev=a["rev"], title="A", body="%s\n%s\n%s" % (ia["markdown"], ib["markdown"], loose["markdown"]))
        tok = self.share(a["id"])
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn("/n/%s/img/%s" % (tok, ia["id"]), page)
        self.assertNotIn(ib["id"], page)                       # 别的文章的图不渲染
        self.assertIn("/n/%s/img/%s" % (tok, loose["id"]), page)   # 没归属的图：保存时认领到 A
        self.assertEqual(self.pub("/n/%s/img/%s" % (tok, ia["id"]))[0], 200)
        st, hd, _ = self.pub("/n/%s/img/%s" % (tok, ib["id"]))
        self.assertEqual(st, 404)
        tb = self.share(b["id"])
        self.assertEqual(self.pub("/n/%s/img/%s" % (tb, ia["id"]))[0], 404)
        st, hd, body = self.pub("/n/%s/img/%s" % (tok, ia["id"]))
        self.assertEqual(hd["content-type"], "image/png")
        self.assertEqual(hd["x-content-type-options"], "nosniff")

    def test_work_record_share_needs_confirm(self):
        w = self.save(cat="work", body="拜访客户", fields={"customer_project": "甲"})
        st, r = self.js("POST", "/api/jot/share", {"id": w["id"], "on": True})
        self.assertEqual(st, 409)
        self.assertTrue(r.get("need_confirm"))
        st, r = self.js("POST", "/api/jot/share", {"id": w["id"], "on": True, "confirm_work": "yes"})
        self.assertEqual(st, 409)                            # 必须是 true，不是任意真值
        tok = self.share(w["id"], confirm_work=True)
        st, hd, raw = self.pub("/n/" + tok)
        self.assertEqual(st, 200)
        self.assertIn("拜访客户", raw.decode("utf-8"))


class CoverTest(NotesBase):
    def test_default_first_small_and_chosen(self):
        it = self.save(title="无图", body="没有图片")
        tok = self.share(it["id"])
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn('content="http://127.0.0.1:%d/n/-/cover.png"' % self.port, page)
        body = page.split("<body>", 1)[1]
        self.assertTrue(body.startswith('<div class="wxc"><img src="/n/-/cover.png"'), body[:120])
        st, hd, raw = self.pub("/n/-/cover.png")
        self.assertEqual((st, hd["content-type"]), (200, "image/png"))
        self.assertEqual(core._dims(raw), (600, 600))
        # 小图跳过，第一张够大的图做封面；正式地址用 public_url
        _, small = self.upload(png(100, 100), it["id"])
        _, big = self.upload(png(640, 480), it["id"])
        self.save(id=it["id"], title="有图", body=small["markdown"] + "\n" + big["markdown"])
        with open(spath("public_url.txt"), "w") as f:
            f.write("https://wz.example.com")
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn('<meta property="og:image" content="https://wz.example.com/n/%s/img/%s">' % (tok, big["id"]), page)
        self.assertIn('<meta property="og:url" content="https://wz.example.com/n/%s">' % tok, page)
        self.assertTrue(page.split("<body>", 1)[1].startswith('<div class="wxc"><img src="/n/%s/img/%s"' % (tok, big["id"])))
        self.assertNotIn('style="display:none"', page)
        # 自选封面：显示在文章最上面；只能选本篇的图
        st, r = self.js("POST", "/api/jot/cover", {"id": it["id"], "img": big["id"]})
        self.assertEqual(st, 200, r)
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn('<img class="hero" src="/n/%s/img/%s"' % (tok, big["id"]), page)
        self.assertNotIn('class="wxc"', page)
        self.assertLess(page.index('class="hero"'), page.index("<h1>"))
        other = self.save(title="别的", body="x")
        _, oimg = self.upload(png(400, 400), other["id"])
        st, r = self.js("POST", "/api/jot/cover", {"id": it["id"], "img": oimg["id"]})
        self.assertEqual(st, 400)


class StorageTest(NotesBase):
    def test_empty_and_limits(self):
        for p in ({"cat": "idea", "title": " ", "body": " \n "}, {"cat": "nope", "body": "x"},
                  {"cat": "idea", "title": "t" * 201, "body": "x"}, {"cat": "idea", "body": "x" * (core.BODY_MAX + 1)},
                  {"cat": "idea", "body": "x", "tags": ["t%d" % i for i in range(21)]},
                  {"cat": "idea", "body": "x", "tags": ["长" * 25]}, {"cat": "idea", "body": 123},
                  {"cat": "idea", "body": "x", "date": "2026-13-40"},
                  {"cat": "work", "body": "  "}, {"cat": "work", "body": "x" * 8001},
                  {"id": "../../etc", "cat": "idea", "body": "x"}):
            st, r = self.js("POST", "/api/jot/save", p)
            self.assertEqual(st, 400, (p if len(str(p)) < 200 else p.keys(), r))
        it = self.save(body="x" * core.BODY_MAX)
        self.assertEqual(len(it["body"]), core.BODY_MAX)
        try:
            st, r = self.js("POST", "/api/jot/save", b"{" + b" " * (core.REQ_MAX + 10) + b"}")
            self.assertEqual(st, 413)
        except (BrokenPipeError, ConnectionResetError):
            pass    # 服务端按 Content-Length 先回 413 并断开，客户端还在发送时会断管，同样算拒绝
        st, r = self.js("POST", "/api/jot/save", b"not json")
        self.assertEqual(st, 400)
        st, r = self.js("POST", "/api/jot/save", {"id": "c" * 32, "cat": "idea", "body": "x"})
        self.assertEqual(st, 404)
        st, r = self.js("POST", "/api/jot/save", {"id": it["id"], "cat": "work", "body": "x"})
        self.assertEqual(st, 400)   # 已有随手记不能改成工作记录

    def test_tags_search_archive(self):
        self.save(cat="insight", title="读书笔记", body="关于 **产品** 的想法", tags="读书 产品", date="2026-10-03")
        self.save(cat="diary", title="周末", body="去爬山", tags=["生活"], date="2026-11-20")
        self.save(cat="work", body="和乙公司谈报价", fields={"customer_project": "乙公司", "work_date": "2026-11-21", "category": "报价/订单"},
                  tags="报价")
        st, r = self.js("GET", "/api/jot/list")
        self.assertEqual(r["total"], 3)
        self.assertEqual([x["cat"] for x in r["items"]], ["work", "diary", "insight"])   # 按日期倒序
        self.assertEqual(dict(r["months"]), {"2026-11": 2, "2026-10": 1})
        self.assertEqual(self.js("GET", "/api/jot/list?q=%E4%BA%A7%E5%93%81")[1]["total"], 1)     # 产品
        self.assertEqual(self.js("GET", "/api/jot/list?q=%E4%B9%99%E5%85%AC%E5%8F%B8")[1]["total"], 1)   # 乙公司（工作记录字段）
        self.assertEqual(self.js("GET", "/api/jot/list?tag=%E7%94%9F%E6%B4%BB")[1]["total"], 1)
        self.assertEqual(self.js("GET", "/api/jot/list?month=2026-11")[1]["total"], 2)
        self.assertEqual(self.js("GET", "/api/jot/list?cat=work")[1]["items"][0]["sub"], "报价/订单")
        self.assertEqual(self.js("GET", "/api/jot/list?limit=abc")[0], 400)

    def test_concurrent_saves(self):
        it = self.save(body="v0")
        res = []

        def go(i):
            res.append(self.js("POST", "/api/jot/save", {"id": it["id"], "rev": it["rev"], "cat": "idea", "body": "v%d" % i})[0])
        ts = [threading.Thread(target=go, args=(i,)) for i in range(10)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(res), [200] + [409] * 9)
        got = self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]
        self.assertEqual(got["rev"], it["rev"] + 1)
        # 并发新建：一个不丢
        ts = [threading.Thread(target=lambda i=i: self.save(body="new %d" % i)) for i in range(15)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(self.js("GET", "/api/jot/list?q=new")[1]["total"], 15)
        # 工作记录同一版本并发：只有一个成功
        w = self.save(cat="work", body="w0")
        res2 = []

        def gw(i):
            res2.append(self.js("POST", "/api/jot/save", {"id": w["id"], "rev": w["rev"], "cat": "work", "fields": {"content": "并发 %d" % i}})[0])
        ts = [threading.Thread(target=gw, args=(i,)) for i in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(res2), [200] + [409] * 5)
        st, r = self.js("POST", "/api/jot/save", {"id": it["id"], "rev": 1, "cat": "idea", "body": "stale"})
        self.assertEqual(st, 409)
        self.assertTrue(r["conflict"])
        self.assertIn("item", r)

    def test_image_upload_validation(self):
        st, r = self.upload(b"<svg onload=alert(1)>")
        self.assertEqual(st, 400)
        st, r = self.upload(b"GIF89a" + b"\x00" * 20)
        self.assertEqual((st, r["mime"]), (200, "image/gif"))
        st, hd, raw = self.req("GET", "/api/jot/img?id=" + r["id"])
        self.assertEqual((st, hd["content-type"], hd["x-content-type-options"]), (200, "image/gif", "nosniff"))
        st, r = self.js("POST", "/api/jot/img/upload", b"", headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(st, 400)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.putrequest("POST", "/api/jot/img/upload")
        c.putheader("Cookie", "wb_sess=" + self.token)
        c.putheader("X-WB", "1")
        c.putheader("Content-Length", str(core.IMG_MAX + 1))
        c.endheaders()
        self.assertEqual(c.getresponse().status, 413)
        c.close()

    def test_delete_removes_images_and_share(self):
        it = self.save(body="x")
        _, im = self.upload(png(10, 10), it["id"])
        tok = self.share(it["id"])
        st, r = self.js("POST", "/api/jot/delete", {"id": it["id"]})
        self.assertEqual(st, 200)
        self.assertIsNone(core.img_meta(im["id"]))
        self.assertEqual(self.pub("/n/" + tok)[0], 404)
        self.assertEqual(self.js("POST", "/api/jot/delete", {"id": it["id"]})[0], 404)

    def test_files_are_private(self):
        it = self.save(body="x")
        mode = os.stat(os.path.join(core.root(), "items", it["id"] + ".json")).st_mode & 0o777
        self.assertEqual(mode, 0o600)
        self.assertEqual(os.stat(core.root()).st_mode & 0o777, 0o700)


class WorkRecordsMergeTest(NotesBase):
    def test_old_and_new_see_each_other(self):
        st, r = self.js("POST", "/api/work-records/save", {"work_date": "2026-11-26", "customer_project": "旧页面客户",
                                                           "category": "客户跟进", "content": "旧页面写的", "result": "", "next_step": ""})
        self.assertEqual(st, 200, r)
        rid = r["record"]["id"] if "record" in r else r.get("item", {}).get("id")
        lst = self.js("GET", "/api/jot/list?cat=work")[1]
        self.assertEqual(lst["items"][0]["id"], "wr-" + rid)
        got = self.js("GET", "/api/jot/get?id=wr-" + rid)[1]["item"]
        self.assertEqual((got["title"], got["body"], got["fields"]["category"]), ("旧页面客户", "旧页面写的", "客户跟进"))
        # 随手记里改 → 旧接口看到；tags 存附加信息，不进 work_records.json
        self.save(id=got["id"], rev=got["rev"], cat="work", tags="重点",
                  fields=dict(got["fields"], content="随手记里改的 **加粗**", next_step="下周回访"))
        old = self.js("GET", "/api/work-records")[1]["records"]
        self.assertEqual(old[0]["content"], "随手记里改的 **加粗**")
        self.assertEqual(old[0]["next_step"], "下周回访")
        self.assertNotIn("tags", old[0])
        new = self.save(cat="work", body="随手记新建的", fields={"customer_project": "新客户"})
        old = self.js("GET", "/api/work-records")[1]
        self.assertIn(new["id"][3:], [x["id"] for x in old["records"]])
        st, r = self.js("GET", "/api/agent/data?name=work_records", auth=False, agent=self.atok)
        self.assertEqual(st, 200)
        self.assertIn(new["id"][3:], [x["id"] for x in r["data"]])
        with open(spath("work_records.json"), encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(len(raw), 2)                     # 只有一份数据，没有复制
        # 旧接口改了内容 → 随手记拿旧版本号保存会冲突
        g = self.js("GET", "/api/jot/get?id=" + new["id"])[1]["item"]
        self.js("POST", "/api/work-records/save", dict(g["fields"], id=new["id"][3:], content="旧页面又改了"))
        st, r = self.js("POST", "/api/jot/save", {"id": new["id"], "rev": g["rev"], "cat": "work", "fields": dict(g["fields"], content="冲突")})
        self.assertEqual(st, 409)
        # 旧接口删除 → 随手记里也没了
        self.js("POST", "/api/work-records/delete", {"id": new["id"][3:]})
        self.assertEqual(self.js("GET", "/api/jot/get?id=" + new["id"])[0], 404)
        # 随手记删除 → 旧接口也没了
        self.js("POST", "/api/jot/delete", {"id": "wr-" + rid})
        self.assertNotIn(rid, [x["id"] for x in self.js("GET", "/api/work-records")[1]["records"]])
        self.assertEqual(self.req("GET", "/?mode=records&_wb_player_frame=1")[0], 302)   # 2026-11-28 起随手记启用时旧页跳到工作记录分类

    def test_broken_work_file_does_not_break_notes(self):
        self.save(body="照常")
        with open(spath("work_records.json"), "w") as f:
            f.write("{bad")
        st, r = self.js("GET", "/api/jot/list")
        self.assertEqual((st, r["total"]), (200, 1))
        self.assertEqual(core.cleanup()["img"], 0)


class RecordsMergedTest(NotesBase):
    """2026-11-28 需求：「插件名称都改成随手记 工作记录这个插件就删除 多余的」——旧档案并入随手记，数据不动。"""

    def _wr(self, **kw):
        d = dict({"work_date": "2026-11-20", "customer_project": "甲公司", "category": "客户跟进", "content": "内容",
                  "result": "", "next_step": "", "reminder_date": ""}, **kw)
        st, r = self.js("POST", "/api/work-records/save", d)
        self.assertEqual(st, 200, r)
        return r["record"]["id"]

    def test_old_page_redirects_and_data_untouched(self):
        rid = self._wr(content="旧数据一条")
        with open(spath("work_records.json"), "rb") as f:
            before = f.read()
        for q, loc in (("/?mode=records", "/?mode=notes&cat=work"),
                       ("/?mode=records&_wb_player_frame=1", "/?mode=notes&cat=work&_wb_player_frame=1")):
            st, hd, raw = self.req("GET", q)
            self.assertEqual((st, hd.get("location")), (302, loc))
        with open(spath("work_records.json"), "rb") as f:
            self.assertEqual(f.read(), before)                       # 数据一字不动
        self.assertIn(rid, [x["id"] for x in self.js("GET", "/api/work-records")[1]["records"]])
        self.assertEqual(self.js("GET", "/api/agent/data?name=work_records", auth=False, agent=self.atok)[0], 200)
        st, hd, raw = self.req("GET", "/?mode=home&_wb_player_frame=1")
        page = raw.decode("utf-8")
        self.assertIn('href="/?mode=notes&cat=work"', page)          # 首页卡片的「工作记录 →」
        self.assertNotIn('href="/?mode=records"', page)
        self.assertNotIn("工作记录档案", page)

    def test_direct_param_opens_work_cat(self):
        st, hd, raw = self.req("GET", "/?mode=notes&cat=work&_wb_player_frame=1")
        page = raw.decode("utf-8")
        self.assertIn('data-cat="work"', page)
        self.assertRegex(page, r'class="chip on" data-cat="work"')
        self.assertIn('<div class="nb-wrf" id="nbWrf" role="group" aria-label="工作记录筛选">', page)   # 不带 hidden
        st, hd, raw = self.req("GET", "/?mode=notes&_wb_player_frame=1")
        self.assertIn('id="nbWrf" role="group" aria-label="工作记录筛选" hidden', raw.decode("utf-8"))

    def test_work_filters(self):
        self._wr(customer_project="甲公司", category="客户跟进", work_date="2026-11-01", reminder_date="2020-01-01")
        self._wr(customer_project="乙项目", category="报价", work_date="2026-11-15", reminder_date="")
        self._wr(customer_project="甲公司", category="报价", work_date="2026-11-25", reminder_date=app.user_today())
        self.save(body="普通灵感")
        g = lambda qs: self.js("GET", "/api/jot/list?cat=work&" + qs)[1]
        r = g("")
        self.assertEqual(r["total"], 3)
        self.assertEqual(r["wr"]["customers"], [["乙项目", 1], ["甲公司", 2]])
        self.assertEqual(r["wr"]["subs"], [["客户跟进", 1], ["报价", 2]])
        self.assertEqual(g("customer=%E7%94%B2%E5%85%AC%E5%8F%B8")["total"], 2)
        self.assertEqual(g("sub=%E6%8A%A5%E4%BB%B7")["total"], 2)
        self.assertEqual(g("from=2026-11-10&to=2026-11-20")["total"], 1)
        self.assertEqual(g("due=has")["total"], 2)
        self.assertEqual(g("due=overdue")["total"], 1)
        self.assertEqual(g("due=soon")["total"], 1)
        self.assertEqual(g("due=bad&from=x")["total"], 3)            # 不合格参数忽略
        r = self.js("GET", "/api/jot/list?customer=%E7%94%B2%E5%85%AC%E5%8F%B8")[1]
        self.assertEqual(r["total"], 4)                               # 不在工作记录分类时不生效
        self.assertNotIn("wr", r)

    def test_disabled_notes_keeps_old_page(self):
        self.state["notes"] = False
        ext_module._enabled_cache["map"] = None
        try:
            st, hd, raw = self.req("GET", "/?mode=records&_wb_player_frame=1")
            self.assertEqual(st, 200)
            self.assertIn("工作记录档案", raw.decode("utf-8"))
            self.assertIn('data-nav="records"', raw.decode("utf-8"))
            st, hd, raw = self.req("GET", "/?mode=home&_wb_player_frame=1")
            self.assertIn('href="/?mode=records"', raw.decode("utf-8"))
        finally:
            self.state["notes"] = True
            ext_module._enabled_cache["map"] = None

    @unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 Playwright + chromium")
    def test_browser_screenshots(self):
        self._wr(customer_project="甲公司", category="客户跟进", content="跟进报价", reminder_date="2026-12-01")
        self._wr(customer_project="乙项目", category="报价", content="发报价单", work_date="2026-11-26")
        self.save(body="一条灵感")
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            try:
                for name, vw, vh, mob in (("desktop", 1280, 860, False), ("mobile", 390, 844, True)):
                    ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mob, has_touch=mob)
                    ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                    pg = ctx.new_page()
                    errs = []
                    pg.on("pageerror", lambda e: errs.append(str(e)))
                    pg.goto("http://127.0.0.1:%d/?mode=records&_wb_player_frame=1" % self.port)   # 旧地址 → 302
                    self.assertIn("mode=notes&cat=work", pg.url)
                    pg.wait_for_selector(".nb-item")
                    self.assertEqual(pg.locator(".nb-item").count(), 2)
                    self.assertTrue(pg.locator("#nbWrf").is_visible())
                    self.assertEqual(pg.locator('aside.nav a[data-nav="records"]').count(), 0)
                    pg.select_option("#nbWfCust", "甲公司")
                    pg.wait_for_function("document.querySelectorAll('.nb-item').length===1")
                    over = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    self.assertLessEqual(over, 0, name)
                    pg.screenshot(path="/tmp/merge-records-%s.png" % name)
                    pg.click('#nbCats .chip[data-cat="idea"]')
                    pg.wait_for_function("document.getElementById('nbWrf').hidden")
                    self.assertEqual(errs, [])
                    ctx.close()
            finally:
                br.close()


class MusicTest(NotesBase):
    def _shared_with_song(self):
        self.nav_on()
        it = self.save(title="有歌", body="听")
        st, r = self.js("POST", "/api/jot/song", {"id": it["id"], "song": SONG})
        self.assertEqual(st, 200, r)
        return it, self.share(it["id"])

    def test_player_shown_and_proxy_hides_upstream(self):
        it, tok = self._shared_with_song()
        st, hd, raw = self.pub("/n/" + tok)
        page = raw.decode("utf-8")
        self.assertEqual(page.count("<audio"), 1)
        self.assertIn('src="/n/%s/audio"' % tok, page)
        self.assertNotIn("autoplay", page)
        self.assertNotIn(ND_HOST, page)
        st, hd, body = self.pub("/n/%s/audio" % tok)
        self.assertEqual((st, body), (200, AUDIO))
        self.assertNotIn(ND_HOST, json.dumps(hd))
        self.assertNotIn("pw-secret", json.dumps(hd))
        self.assertTrue(all("id=s1" in u for u, _ in self.nd.calls if "stream.view" in u))
        st, hd, body = self.pub("/n/%s/art" % tok)
        self.assertEqual((st, hd["content-type"]), (200, "image/png"))

    def test_range(self):
        it, tok = self._shared_with_song()
        st, hd, body = self.pub("/n/%s/audio" % tok, headers={"Range": "bytes=100-199"})
        self.assertEqual(st, 206)
        self.assertEqual(body, AUDIO[100:200])
        self.assertEqual(hd["content-range"], "bytes 100-199/%d" % len(AUDIO))
        self.assertEqual(hd["accept-ranges"], "bytes")
        st, hd, body = self.pub("/n/%s/audio" % tok, headers={"Range": "bytes=10000-"})
        self.assertEqual((st, body), (206, AUDIO[10000:]))
        st, hd, body = self.pub("/n/%s/audio" % tok, headers={"Range": "bytes=999999-"})
        self.assertEqual(st, 416)
        self.assertEqual(hd.get("content-range"), "bytes */%d" % len(AUDIO))
        st, hd, body = self.pub("/n/%s/audio" % tok, headers={"Range": "items=1-2"})
        self.assertEqual(st, 416)

    def test_only_that_song_and_other_tokens(self):
        it, tok = self._shared_with_song()
        other = self.save(title="无歌", body="x")
        t2 = self.share(other["id"])
        self.assertEqual(self.pub("/n/%s/audio" % t2)[0], 404)
        self.assertNotIn("<audio", self.pub("/n/" + t2)[2].decode("utf-8"))
        self.assertEqual(self.pub("/n/%s/audio?id=other" % tok)[0], 200)
        self.assertTrue(all("id=s1" in u for u, _ in self.nd.calls if "stream.view" in u))
        self.assertEqual(self.pub("/n/%s/audio" % ("Z" * 32))[0], 404)

    def test_navidrome_down_hides_player(self):
        it, tok = self._shared_with_song()
        music.forget()
        self.nd.down = True
        st, hd, raw = self.pub("/n/" + tok)
        self.assertEqual(st, 200)
        page = raw.decode("utf-8")
        self.assertNotIn("<audio", page)
        self.assertIn("听", page)
        st, hd, body = self.pub("/n/%s/audio" % tok)
        self.assertEqual(st, 502)
        self.assertNotIn(ND_HOST.encode(), body)
        os.remove(spath("navidrome.json"))   # 没配置也一样
        music.forget()
        self.nd.down = False
        # （test_player_backend 会在导入时把 navidrome_config 换成固定值，这里显式模拟「没配置」）
        with patch.object(music.player, "navidrome_config", return_value=None):
            self.assertNotIn("<audio", self.pub("/n/" + tok)[2].decode("utf-8"))
            self.assertEqual(self.pub("/n/%s/audio" % tok)[0], 404)

    def test_bad_song(self):
        it = self.save(body="x")
        for s in ({"id": "../x"}, {"id": ""}, "str", {"title": "no id"}):
            self.assertEqual(self.js("POST", "/api/jot/song", {"id": it["id"], "song": s})[0], 400)
        st, r = self.js("POST", "/api/jot/song", {"id": it["id"], "song": dict(SONG, title="<script>x</script>" * 30)})
        self.assertEqual(st, 200)
        self.assertLessEqual(len(r["item"]["song"]["title"]), 200)
        self.assertEqual(self.js("POST", "/api/jot/song", {"id": it["id"], "song": None})[1]["item"]["song"], None)


class AgentToolTest(NotesBase):
    def test_tools_listed_with_flags(self):
        st, r = self.js("GET", "/api/agent/plugins/tools", auth=False, agent=self.atok)
        mine = {t["action"]: t for t in r["tools"] if t["plugin"] == "notes"}
        self.assertEqual(set(mine), {"list", "search", "read", "save_version", "create"})
        self.assertTrue(mine["save_version"]["write"] and mine["create"]["write"])
        self.assertFalse(mine["read"]["write"])
        self.assertNotIn("share", " ".join(mine))
        self.assertIn("notes", r["data"])

    def test_bad_params(self):
        it = self.save(body="x")
        cases = [("list", {"cat": "bad"}, 400), ("list", {"limit": "x"}, 400), ("list", {"q": 5}, 400),
                 ("search", {}, 400), ("search", {"q": "  "}, 400), ("read", {}, 400), ("read", {"id": "../x"}, 400),
                 ("read", {"id": "d" * 32}, 404), ("save_version", {"id": it["id"]}, 400),
                 ("save_version", {"id": it["id"], "body": 5}, 400), ("save_version", {"id": "wr-" + "e" * 32, "body": "x"}, 404),
                 ("create", {"cat": "work", "body": "x"}, 400), ("create", {"cat": "idea"}, 400),
                 ("create", {"cat": "idea", "body": ["x"]}, 400), ("nope", {}, 404)]
        for action, p, code in cases:
            st, r = self.tool(action, p)
            self.assertEqual(st, code, (action, p, r))
        st, r = self.tool("read", {"id": it["id"]})
        self.assertEqual(st, 200)
        self.assertNotIn("token", json.dumps(r))
        self.assertEqual(self.tool("list", {}, tok="bad")[0], 401)

    def test_handoff_save_version_notify_adopt(self):
        it = self.save(title="原标题", body="第一行\n第二行", tags="旧")
        other = self.save(title="另一篇", body="y")
        st, r = self.tool("save_version", {"id": other["id"], "body": "x"})
        self.assertEqual(st, 200, r)                           # 2026-12-02 二期：没交给它也能写回新版本（原来 403；原文不动、能撤销）
        st, r = self.js("POST", "/api/handoff", {"plugin": "notes", "agent": self.aid, "text": "润色",
                                                 "objects": [{"type": "note", "id": it["id"], "name": "x"}]})
        self.assertEqual(st, 200, r)
        msg = chat_mod.chat_load(self.aid)[-1]["text"]
        self.assertIn("notes.save_version", msg)
        self.assertIn("原标题", msg)
        st, r = self.js("POST", "/api/handoff", {"plugin": "notes", "agent": self.aid, "text": "x",
                                                 "objects": [{"type": "file", "id": it["id"]}]})
        self.assertEqual(st, 400)
        st, r = self.tool("save_version", {"id": it["id"], "body": "第一行\n第二行改了", "title": "新标题", "tags": ["新"], "note": "润色"})
        self.assertEqual(st, 200, r)
        vid = r["version"]["vid"]
        last = chat_mod.chat_load(self.aid)[-1]
        self.assertEqual(last["from"], app_config.NOTIFY_SENDER)
        self.assertIn("【随手记】", last["text"])
        self.assertIn("mode=notes&id=" + it["id"], last["text"])
        cur = self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]
        self.assertEqual(cur["body"], "第一行\n第二行")            # 原文没动
        self.assertEqual(len(cur["versions"]), 1)
        st, d = self.js("GET", "/api/jot/diff?id=%s&vid=%s" % (it["id"], vid))
        self.assertEqual([l["t"] for l in d["lines"]], ["same", "del", "add"])
        self.assertEqual(d["title"], {"old": "原标题", "new": "新标题"})
        self.assertTrue(any(p[0] for p in d["lines"][2]["parts"]))
        st, r = self.js("POST", "/api/jot/version/adopt", {"id": it["id"], "vid": vid, "rev": cur["rev"] - 1})
        self.assertEqual(st, 409)
        st, r = self.js("POST", "/api/jot/version/adopt", {"id": it["id"], "vid": vid, "rev": cur["rev"]})
        self.assertEqual(st, 200, r)
        new = r["item"]
        self.assertEqual((new["body"], new["title"], new["tags"]), ("第一行\n第二行改了", "新标题", ["新"]))
        self.assertEqual(len(new["versions"]), 1)
        self.assertEqual(new["versions"][0]["by_name"], "原文")      # 采用前的原文存成版本
        back = new["versions"][0]["vid"]
        self.assertEqual(self.js("POST", "/api/jot/version/delete", {"id": it["id"], "vid": back})[0], 200)
        self.assertEqual(self.js("POST", "/api/jot/version/delete", {"id": it["id"], "vid": back})[0], 404)
        self.assertEqual(self.js("GET", "/api/jot/diff?id=%s&vid=nope" % it["id"])[0], 404)
        # 别的 Agent（没交给它）：原来 403；2026-12-02 二期起也能写回新版本（原文不动、首页能撤销），放到最后测，不打乱上面的版本数
        n0 = len(self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]["versions"])
        st, r2 = self.tool("save_version", {"id": it["id"], "body": "x"}, tok=self.atok2)
        self.assertEqual(st, 200, r2)
        cur = self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]
        self.assertEqual((len(cur["versions"]), cur["body"]), (n0 + 1, "第一行\n第二行改了"))   # 原文没动

    def test_work_record_version_and_big_body_endpoint(self):
        w = self.save(cat="work", body="原工作内容", fields={"customer_project": "丙"})
        self.js("POST", "/api/handoff", {"plugin": "notes", "agent": self.aid, "text": "润色",
                                         "objects": [{"type": "note", "id": w["id"]}]})
        big = "长" * 7000
        st, r = self.js("POST", "/api/agent/jot/version?id=" + w["id"], {"body": big, "note": "大"}, auth=False, xwb=False, agent=self.atok)
        self.assertEqual(st, 200, r)
        st, r = self.js("POST", "/api/agent/jot/version?id=" + w["id"], {"body": "x" * 8001}, auth=False, xwb=False, agent=self.atok)
        self.assertEqual(st, 400)
        st, r = self.js("POST", "/api/agent/jot/version?id=" + w["id"], {"body": "x"}, auth=False, xwb=False)
        self.assertEqual(st, 401)
        cur = self.js("GET", "/api/jot/get?id=" + w["id"])[1]["item"]
        vid = cur["versions"][0]["vid"]
        st, r = self.js("POST", "/api/jot/version/adopt", {"id": w["id"], "vid": vid, "rev": cur["rev"]})
        self.assertEqual(st, 200, r)
        old = [x for x in self.js("GET", "/api/work-records")[1]["records"] if x["id"] == w["id"][3:]][0]
        self.assertEqual(old["content"], big)
        self.assertEqual(old["customer_project"], "丙")

    def test_create_draft_and_limits(self):
        st, r = self.tool("create", {"cat": "article", "title": "11 月回顾", "body": "本月……", "tags": ["回顾"]})
        self.assertEqual(st, 200, r)
        it = self.js("GET", "/api/jot/get?id=" + r["id"])[1]["item"]
        self.assertTrue(it["draft"])
        self.assertFalse(it["share"]["on"])
        self.assertIn("草稿", chat_mod.chat_load(self.aid)[-1]["text"])
        self.assertEqual(self.tool("save_version", {"id": r["id"], "body": "改"})[0], 200)   # 自己建的可以写回
        self.save(id=r["id"], cat="article", title="11 月回顾", body="我改过")
        self.assertFalse(self.js("GET", "/api/jot/get?id=" + r["id"])[1]["item"]["draft"])
        core._creates[self.aid] = [time.time()] * core.CREATE_PER_DAY
        self.assertEqual(self.tool("create", {"cat": "idea", "body": "x"})[0], 429)

    def test_agent_grant_and_versions_cap(self):
        """原来要 patch「所有 Agent 已授权」；2026-12-02 二期起不用授权，直接测别的 Agent 写回和版本上限。"""
        it = self.save(body="x")
        self.assertEqual(self.tool("save_version", {"id": it["id"], "body": "y"}, tok=self.atok2)[0], 200)
        for i in range(core.VERSIONS_MAX - 1):
            self.assertEqual(self.tool("save_version", {"id": it["id"], "body": "y%d" % i})[0], 200)
        self.assertEqual(self.tool("save_version", {"id": it["id"], "body": "over"})[0], 409)

    def test_all_agents_grant_real_path(self):
        """原「授权所有 Agent 后能写回没交给它的那篇」→ 2026-12-02 二期：不用授权就能写回（新版本，原文不动、首页能撤销）；
        授权接口 410；总开关关着时能力调用进待确认，直通路由 /api/agent/jot/version 403。"""
        from wbcore import agent_confirm
        it = self.save(body="x")
        self.assertEqual(self.tool("save_version", {"id": it["id"], "body": "y"}, tok=self.atok2)[0], 200)
        self.assertNotIn("agent_write", self.js("GET", "/api/jot/status")[1])
        grant = {"op": "grant", "caller": "agent:*", "capability": "notes.save_version"}
        self.assertEqual(self.js("POST", "/api/capabilities/grants", grant)[0], 410)
        agent_confirm.set_direct(False)
        try:
            st, r = self.tool("save_version", {"id": it["id"], "body": "z"}, tok=self.atok2)
            self.assertEqual(st, 202, r)
            st, r = self.js("POST", "/api/agent/jot/version?id=" + it["id"], {"body": "z"}, auth=False, xwb=False, agent=self.atok2)
            self.assertEqual((st, r.get("error")), (403, "needs_confirm"), r)
            st, r = self.js("POST", "/api/agent/jot/create", {"cat": "idea", "body": "z"}, auth=False, xwb=False, agent=self.atok2)
            self.assertEqual(st, 403, r)
        finally:
            agent_confirm.set_direct(True)
            # 拒掉这里留下的待确认：不然同一进程里后面的浏览器用例一开页面就弹确认窗、挡住点击
            for c in agent_confirm.pending():
                self.assertEqual(agent_confirm.decide(c["id"], "deny")[0], 200)
        self.assertEqual(len(core.get_item(it["id"]).get("versions") or []), 1, "关着时没写进去")

    def test_data_endpoint(self):
        self.save(title="数据", body="x")
        st, r = self.js("GET", "/api/agent/data?name=notes", auth=False, agent=self.atok)
        self.assertEqual(st, 200)
        self.assertEqual(r["data"]["data"][0]["title"], "数据")


class AuthTest(NotesBase):
    def test_login_xwb_required(self):
        it = self.save(body="x")
        for path in ("/api/jot/list", "/api/jot/get?id=" + it["id"], "/api/jot/status", "/api/jot/img?id=" + "a" * 32,
                     "/api/jot/diff?id=" + it["id"] + "&vid=x"):
            self.assertEqual(self.req("GET", path, auth=False)[0], 401, path)
        for path, body in (("/api/jot/save", {"cat": "idea", "body": "x"}), ("/api/jot/render", {"body": "x"}),
                           ("/api/jot/share", {"id": it["id"], "on": True}), ("/api/jot/delete", {"id": it["id"]}),
                           ("/api/jot/img/upload", png(5, 5))):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, xwb=False)[0], 403, path)
        self.assertEqual(self.req("POST", "/api/jot/save", {"cat": "idea", "body": "x"},
                                  headers={"Origin": "https://evil.example"})[0], 403)
        st, hd, raw = self.req("GET", "/?mode=notes", auth=False)
        self.assertNotIn(b"nbApp", raw)
        self.assertFalse(self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]["share"]["on"])

    def test_render_endpoint_same_renderer(self):
        st, r = self.js("POST", "/api/jot/render", {"body": "<script>x</script> **b**"})
        self.assertEqual(st, 200)
        self.assertIn("&lt;script&gt;", r["html"])
        self.assertIn("<strong>b</strong>", r["html"])


class DisabledPackTest(NotesBase):
    def test_routes_gone_but_work_records_fine(self):
        it = self.save(body="x")
        tok = self.share(it["id"])
        self.js("POST", "/api/work-records/save", {"work_date": "2026-11-27", "content": "停用时也能记"})
        self.state["notes"] = False
        ext_module._enabled_cache["map"] = None
        try:
            self.assertEqual(self.req("GET", "/api/jot/list")[0], 404)
            self.assertNotEqual(self.req("POST", "/api/jot/save", {"cat": "idea", "body": "x"})[0], 200)
            st, hd, raw = self.pub("/n/" + tok)
            self.assertNotIn("<article", raw.decode("utf-8", "ignore"))
            self.assertNotEqual(self.pub("/n/-/cover.png")[1].get("content-type"), "image/png")
            st, r = self.js("POST", "/api/agent/plugins/call", {"plugin": "notes", "action": "list", "params": {}}, auth=False, xwb=False, agent=self.atok)
            self.assertEqual((st, r["error"]), (409, "provider_disabled"))   # 能力注册表：提供方停用 = 409
            st, hd, raw = self.req("GET", "/?mode=notes&_wb_player_frame=1")
            self.assertNotIn(b"nbApp", raw)
            self.assertNotIn(b'href="/?mode=notes"', raw)
            st, r = self.js("GET", "/api/work-records")
            self.assertEqual(st, 200)
            self.assertIn("停用时也能记", [x["content"] for x in r["records"]])
            self.assertEqual(self.js("POST", "/api/work-records/save", {"work_date": "2026-11-27", "content": "再记一条"})[0], 200)
            self.assertEqual(self.js("GET", "/api/agent/data?name=work_records", auth=False, agent=self.atok)[0], 200)
            self.assertEqual(self.req("GET", "/?mode=records&_wb_player_frame=1")[0], 200)
        finally:
            self.state["notes"] = True
            ext_module._enabled_cache["map"] = None
        self.assertEqual(self.pub("/n/" + tok)[0], 200)

    def test_page_and_nav(self):
        st, hd, raw = self.req("GET", "/?mode=notes&_wb_player_frame=1")
        page = raw.decode("utf-8")
        self.assertIn('id="nbApp"', page)
        self.assertIn('href="/?mode=notes"', page)
        self.assertNotIn('data-nav="records"', page)            # 2026-11-28：随手记启用时旧入口并入随手记
        self.assertIn("notes.js?v=" + views.ASSET_VER, page)
        self.assertIn("qrcode.js?v=" + views.ASSET_VER, page)
        st, hd, raw = self.req("GET", '/?mode=notes&id="><script>&_wb_player_frame=1')
        self.assertIn('data-focus=""', raw.decode("utf-8"))
        self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(core.__file__), "static", "qrcode.LICENSE.txt")))

    def test_prefix_mount_rejects_core_paths(self):
        r = ext_module.Registrar("zz")
        for bad in ("/api/", "/static/", "/a", "n/", "/", "/chat/"):
            with self.assertRaises(ValueError):
                r.public_get(bad, lambda *a: None, prefix=True)


class WechatTest(NotesBase):
    def test_signature_matches_wechat_doc_example(self):
        # 微信 JS-SDK 文档「附录 1 - JS-SDK 使用权限签名算法」的示例
        sig = wechat.sign("sM4AOVdWfPE4DxkXGEs8VMCPGGVi4C3VM0P37wVUCFvkVAy_90u5h9nbSlYy3-Sl-HhTdfl2fzFy1AOcHKP7qg",
                          "Wm3WZYTPz0wzccnW", "1414587457", "http://mp.weixin.qq.com?params=value#frag")
        self.assertEqual(sig, "0f9de62fce790f9a083d5c99e95740ceb90c27ed")

    def _creds(self):
        for k, v in (("notes_wx_appid", "wx1234567890abcdef"), ("notes_wx_secret", "s" * 32)):
            with open(spath(k), "w") as f:
                f.write(v)

    def test_ticket_cache_expiry_and_errors(self):
        calls = []
        mode = {"token": "ok", "ticket": "ok"}

        def fake(req, timeout=0):
            url = req.full_url
            calls.append(url.split("?")[0].rsplit("/", 1)[1])
            if "/token" in url:
                if mode["token"] == "down":
                    raise urllib.error.URLError("down")
                return FakeResp(200, json.dumps({"access_token": "AT%d" % len(calls), "expires_in": 7200}).encode())
            if mode["ticket"] == "expired_token":
                mode["ticket"] = "ok"
                return FakeResp(200, json.dumps({"errcode": 42001, "errmsg": "access_token expired"}).encode())
            if mode["ticket"] == "err":
                return FakeResp(200, json.dumps({"errcode": 40164, "errmsg": "invalid ip"}).encode())
            return FakeResp(200, json.dumps({"errcode": 0, "ticket": "TK%d" % len(calls), "expires_in": 7200}).encode())
        with patch.object(wechat, "_urlopen", fake):
            self.assertIsNone(wechat.ticket())          # 没配置：不请求
            self.assertEqual(calls, [])
            self._creds()
            t0 = 1_800_000_000
            t1 = wechat.ticket(now=t0)
            self.assertEqual(calls, ["token", "getticket"])
            self.assertEqual(wechat.ticket(now=t0 + 3000), t1)     # 缓存
            self.assertEqual(len(calls), 2)
            t2 = wechat.ticket(now=t0 + 7200)                     # 过期（提前 5 分钟）→ 重新拿
            self.assertNotEqual(t1, t2)
            self.assertEqual(len(calls), 4)
            self.assertEqual(os.stat(os.path.join(core.root(), "wx_cache.json")).st_mode & 0o777, 0o600)
            # 进程重启：从磁盘缓存读，不再请求
            wechat.reset()
            self.assertEqual(wechat.ticket(now=t0 + 7300), t2)
            self.assertEqual(len(calls), 4)
            # access_token 失效：重拿一次 token
            wechat.reset()
            os.remove(os.path.join(core.root(), "wx_cache.json"))
            mode["ticket"] = "expired_token"
            self.assertTrue(wechat.ticket(now=t0))
            # 接口出错：降级为 None，60 秒内不再请求
            wechat.reset()
            os.remove(os.path.join(core.root(), "wx_cache.json"))
            mode["ticket"] = "err"
            n = len(calls)
            self.assertIsNone(wechat.ticket(now=t0))
            self.assertIsNone(wechat.ticket(now=t0 + 30))
            self.assertEqual(len(calls), n + 2)
            mode["ticket"] = "ok"
            self.assertTrue(wechat.ticket(now=t0 + 61))
            wechat.reset()
            os.remove(os.path.join(core.root(), "wx_cache.json"))
            mode["token"] = "down"
            self.assertIsNone(wechat.config_for("https://x/n/a", now=t0))

    def test_page_loads_sdk_only_when_configured(self):
        it = self.save(title="微信", body="摘要")
        tok = self.share(it["id"])
        self.assertNotIn("jweixin", self.pub("/n/" + tok)[2].decode("utf-8"))

        def fake(req, timeout=0):
            if "/token" in req.full_url:
                return FakeResp(200, b'{"access_token":"AT","expires_in":7200}')
            return FakeResp(200, b'{"errcode":0,"ticket":"TICKET","expires_in":7200}')
        self._creds()
        with patch.object(wechat, "_urlopen", fake):
            st, hd, raw = self.pub("/n/" + tok + "?from=singlemessage")
        page = raw.decode("utf-8")
        self.assertIn('<script src="https://res.wx.qq.com/open/js/jweixin-1.6.0.js"', page)
        self.assertIn("https://res.wx.qq.com/open/js/jweixin-1.6.0.js", hd["content-security-policy"])
        cfg = json.loads(re.search(r"wx\.config\((\{.*?\})\)", page).group(1))
        url = "http://127.0.0.1:%d/n/%s?from=singlemessage" % (self.port, tok)
        self.assertEqual(cfg["signature"], wechat.sign("TICKET", cfg["nonceStr"], str(cfg["timestamp"]), url))
        self.assertIn("updateAppMessageShareData", page)
        self.assertNotIn("TICKET", page)
        self.assertNotIn("s" * 32, page)
        wechat.reset()
        os.remove(os.path.join(core.root(), "wx_cache.json"))   # 没有可用的缓存 ticket 时接口出错 → 降级

        def boom(req, timeout=0):
            raise urllib.error.URLError("down")
        with patch.object(wechat, "_urlopen", boom):
            st, hd, raw = self.pub("/n/" + tok)
        self.assertEqual(st, 200)
        self.assertNotIn("jweixin", raw.decode("utf-8"))
        self.assertNotIn("res.wx.qq.com", hd["content-security-policy"])


class CatsTest(NotesBase):
    """分类自己管理：data/notes/cats.json，新增/改名/排序/删除（迁移文章），work 固定。"""

    def cats(self):
        st, r = self.js("GET", "/api/jot/cats")
        self.assertEqual(st, 200, r)
        return r["cats"]

    def cpost(self, code=200, **p):
        st, r = self.js("POST", "/api/jot/cats", p)
        self.assertEqual(st, code, (p, r))
        return r

    def add(self, name):
        return self.cpost(action="add", name=name)["id"]

    def test_default_cats(self):
        cs = self.cats()
        self.assertEqual([(c["id"], c["name"]) for c in cs], list(core.DEFAULT_CATS))
        self.assertEqual([c["fixed"] for c in cs], [False] * 4 + [True])
        self.assertFalse(os.path.exists(os.path.join(core.root(), "cats.json")))   # 没改过就不写文件
        st, r = self.js("GET", "/api/jot/list")
        self.assertEqual(r["cats"], [list(x) for x in core.DEFAULT_CATS])
        self.assertEqual(set(r["counts"]), {k for k, _ in core.DEFAULT_CATS})
        page = self.req("GET", "/?mode=notes&_wb_player_frame=1")[2].decode("utf-8")
        for k, v in core.DEFAULT_CATS:
            self.assertIn('data-cat="%s">%s<i></i>' % (k, v), page)
        # 坏文件 / 空列表 → 默认值；丢了 work → 补回来
        os.makedirs(core.root(), exist_ok=True)
        for raw in ("{bad", "[]", '{"x": 1}'):
            with open(os.path.join(core.root(), "cats.json"), "w") as f:
                f.write(raw)
            self.assertEqual([c["id"] for c in self.cats()], [k for k, _ in core.DEFAULT_CATS])
        with open(os.path.join(core.root(), "cats.json"), "w") as f:
            json.dump([{"id": "idea", "name": "灵感"}, {"id": "../x", "name": "坏"}, {"id": "idea", "name": "重复"}], f)
        self.assertEqual([c["id"] for c in self.cats()], ["idea", "work"])

    def test_add_study_and_feelings_then_write(self):
        a = self.add("学习笔记")
        b = self.add("心中感想")
        for x in (a, b):
            self.assertRegex(x, r"^c-[0-9a-f]{8}$")
        self.assertNotEqual(a, b)
        with open(os.path.join(core.root(), "cats.json"), encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(raw[-2:], [{"id": a, "name": "学习笔记"}, {"id": b, "name": "心中感想"}])
        self.assertEqual([c["id"] for c in raw[:5]], [k for k, _ in core.DEFAULT_CATS])   # 旧 id 不变
        self.assertEqual(os.stat(os.path.join(core.root(), "cats.json")).st_mode & 0o777, 0o600)
        it = self.save(cat=a, title="Python 装饰器", body="今天学了装饰器", tags="学习")
        self.assertEqual((it["cat"], it["cat_name"]), (a, "学习笔记"))
        self.save(cat=b, body="雨天有点想家")
        st, r = self.js("GET", "/api/jot/list?cat=" + a)
        self.assertEqual((r["total"], r["items"][0]["cat_name"]), (1, "学习笔记"))
        self.assertEqual((r["counts"][a], r["counts"][b]), (1, 1))
        self.assertIn([b, "心中感想"], r["cats"])
        self.assertEqual({c["id"]: c["count"] for c in self.cats()}[a], 1)
        page = self.req("GET", "/?mode=notes&_wb_player_frame=1")[2].decode("utf-8")
        self.assertIn('<option value="%s">学习笔记</option>' % a, page)
        self.assertIn('data-cat="%s">心中感想</button>' % b, page)
        # 已存的随手记能改到新分类，不能改成工作记录
        it2 = self.save(id=it["id"], rev=it["rev"], cat=b, title="x", body="改分类")
        self.assertEqual(it2["cat"], b)
        self.assertEqual(self.js("POST", "/api/jot/save", {"id": it["id"], "cat": "work", "body": "x"})[0], 400)
        # Agent：list 带 cats、能按新分类筛、create 能用新分类，不能用 work / 不存在的
        st, r = self.tool("list", {"cat": b})
        self.assertEqual((st, r["total"]), (200, 2))
        self.assertIn([a, "学习笔记"], r["cats"])
        st, r = self.tool("create", {"cat": a, "title": "学习周报", "body": "本周学了……"})
        self.assertEqual(st, 200, r)
        self.assertEqual(self.js("GET", "/api/jot/get?id=" + r["id"])[1]["item"]["cat_name"], "学习笔记")
        self.assertIn("学习笔记", chat_mod.chat_load(self.aid)[-1]["text"])
        st, r = self.tool("create", {"cat": "c-00000000", "body": "x"})
        self.assertEqual(st, 400)
        self.assertIn(a, r["msg"])
        self.assertEqual(self.tool("list", {"cat": "c-00000000"})[0], 400)
        # 交给 Agent 的说明列出当前分类
        st, r = self.js("POST", "/api/handoff", {"plugin": "notes", "agent": self.aid, "text": "整理",
                                                 "objects": [{"type": "note", "id": it["id"]}]})
        self.assertEqual(st, 200, r)
        msg = chat_mod.chat_load(self.aid)[-1]["text"]
        self.assertIn("%s=学习笔记" % a, msg)
        self.assertIn("心中感想", msg)

    def test_name_rules_and_limit(self):
        a = self.add("学习笔记")
        for name in ("学习笔记", " 学习笔记 ", "灵感", "工作记录", "", "   ", "\x01\x02", None, "一二三四五六七八九十一二三"):
            r = self.cpost(400, action="add", name=name)
            self.assertTrue(r["msg"])
        self.assertEqual(self.add("ABC"), self.cats()[-1]["id"])
        self.cpost(400, action="add", name="abc")                     # 不分大小写算重名
        self.assertEqual(self.cats()[-1]["name"], "ABC")
        x = self.add("一二三四五六七八九十一二")                          # 正好 12 个字
        self.cpost(action="rename", id=x, name="心\x07中  感想")        # 控制字符去掉、空白合并
        self.assertEqual({c["id"]: c["name"] for c in self.cats()}[x], "心中 感想")
        self.cpost(400, action="rename", id=x, name="学习笔记")         # 改名也不能重名
        self.cpost(action="rename", id=a, name="学习笔记")              # 改成自己原来的名字可以
        self.cpost(400, action="nope")
        self.cpost(400, action="add", name="y", id=5)
        n = len(self.cats())
        for i in range(core.CATS_MAX - n):
            self.add("分类%d" % i)
        self.assertEqual(len(self.cats()), core.CATS_MAX)
        r = self.cpost(400, action="add", name="第三十一个")
        self.assertIn(str(core.CATS_MAX), r["msg"])

    def test_rename_shows_in_list_and_public_page(self):
        it = self.save(cat="insight", title="读书", body="一本好书")
        w = self.save(cat="work", body="拜访客户", fields={"customer_project": "甲"})
        tok = self.share(it["id"])
        self.cpost(action="rename", id="insight", name="读书心得")
        r = self.cpost(action="rename", id="work", name="工作日志")         # work 可以改名
        self.assertEqual(r["cats"][-1], {"id": "work", "name": "工作日志", "count": 1, "fixed": True})
        st, r = self.js("GET", "/api/jot/list")
        names = {x["id"]: x["cat_name"] for x in r["items"]}
        self.assertEqual((names[it["id"]], names[w["id"]]), ("读书心得", "工作日志"))
        self.assertEqual(self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]["cat_name"], "读书心得")
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn('<span class="cat">读书心得</span>', page)
        self.assertEqual(self.tool("read", {"id": it["id"]})[1]["note"]["cat_name"], "读书心得")
        self.cpost(404, action="rename", id="c-12345678", name="x")
        self.cpost(400, action="rename", id="idea", name="")
        # 文章删了「文章」分类后，模板里写的是默认分类
        tpl = self.js("GET", "/api/jot/status")[1]["templates"]
        self.assertTrue(any("「文章」草稿（cat 用 \"article\"）" in t[1] for t in tpl))
        self.cpost(action="rename", id="article", name="长文")
        tpl = self.js("GET", "/api/jot/status")[1]["templates"]
        self.assertTrue(any("「长文」草稿" in t[1] for t in tpl))

    def test_order(self):
        ids = lambda: [c["id"] for c in self.cats()]
        a = self.add("学习笔记")
        self.cpost(action="move", id=a, delta=-1)
        self.assertEqual(ids(), ["idea", "insight", "diary", "article", a, "work"])
        self.cpost(action="move", id="idea", delta=-1)                 # 已在最前：不变
        self.cpost(action="move", id="idea", delta=1)
        self.assertEqual(ids()[:2], ["insight", "idea"])
        self.cpost(400, action="move", id="idea", delta=3)
        self.cpost(400, action="move", id="idea", delta="x")
        self.cpost(404, action="move", id="c-ffffffff", delta=1)
        want = ["work", a, "diary", "idea", "insight", "article"]
        self.cpost(action="order", ids=want)
        self.assertEqual(ids(), want)
        self.assertEqual([x[0] for x in self.js("GET", "/api/jot/list")[1]["cats"]], want)
        page = self.req("GET", "/?mode=notes&_wb_player_frame=1")[2].decode("utf-8")
        self.assertLess(page.index('data-cat="work">'), page.index('data-cat="idea">'))
        for bad in (want[:-1], want + ["idea"], want[:-1] + ["c-00000000"], "work", [1, 2]):
            self.cpost(400, action="order", ids=bad)
        self.assertEqual(ids(), want)

    def test_delete_with_migration(self):
        a = self.add("学习笔记")
        b = self.add("心中感想")
        n1 = self.save(cat=a, body="笔记一", tags="x")
        n2 = self.save(cat=a, body="笔记二")
        w = self.save(cat="work", body="工作")
        for p in ({"id": a}, {"id": a, "to": "work"}, {"id": a, "to": a}, {"id": a, "to": "c-00000000"},
                  {"id": a, "to": 5}, {"id": "work", "to": "idea"}, {"id": "work"}):
            r = self.cpost(400, action="delete", **p)
            self.assertTrue(r["msg"], p)
        self.cpost(404, action="delete", id="c-00000000", to="idea")
        self.assertIn(a, [c["id"] for c in self.cats()])                # 失败时什么都没动
        self.assertEqual(self.js("GET", "/api/jot/list?cat=" + a)[1]["total"], 2)
        r = self.cpost(action="delete", id=a, to=b)
        self.assertEqual(r["moved"], 2)
        self.assertNotIn(a, [c["id"] for c in r["cats"]])
        for n in (n1, n2):
            got = self.js("GET", "/api/jot/get?id=" + n["id"])[1]["item"]
            self.assertEqual((got["cat"], got["cat_name"], got["rev"]), (b, "心中感想", n["rev"]))   # 只换分类，版本号不变
        self.assertEqual(self.js("GET", "/api/jot/list?cat=" + b)[1]["total"], 2)
        self.assertEqual(self.js("GET", "/api/jot/list?cat=work")[1]["total"], 1)
        # 编辑器还开着、带着已删的分类保存：不报错，分类保持搬过去的
        got = self.save(id=n1["id"], rev=n1["rev"], cat=a, body="还在编辑")
        self.assertEqual(got["cat"], b)
        # 新建到已删的分类：400
        self.assertEqual(self.js("POST", "/api/jot/save", {"cat": a, "body": "x"})[0], 400)
        # 空分类直接删
        self.cpost(action="delete", id="diary")
        # 内置分类也能删（迁移后）；最后一个非工作记录分类不能删
        for cid in ("idea", "insight", "article"):
            self.cpost(action="delete", id=cid)
        r = self.cpost(400, action="delete", id=b, to="work")
        self.assertIn("至少", r["msg"])
        self.assertEqual([c["id"] for c in self.cats()], ["work", b])
        self.assertEqual(self.js("GET", "/api/jot/get?id=" + w["id"])[0], 200)
        self.assertEqual(notes_pack.templates()[4][1].count(b), 1)    # 文章分类没了：模板用剩下的分类

    def test_orphan_category_shows_uncategorized(self):
        it = self.save(cat="idea", title="异常数据", body="正文", tags="t")
        p = os.path.join(core.root(), "items", it["id"] + ".json")
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        d["cat"] = "c-deadbeef"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        st, r = self.js("GET", "/api/jot/list")
        self.assertEqual(st, 200)
        self.assertEqual((r["items"][0]["cat"], r["items"][0]["cat_name"]), ("c-deadbeef", "未分类"))
        self.assertEqual(r["counts"]["c-deadbeef"], 1)
        st, r = self.js("GET", "/api/jot/get?id=" + it["id"])
        self.assertEqual((st, r["item"]["cat_name"]), (200, "未分类"))
        tok = self.share(it["id"])
        st, hd, raw = self.pub("/n/" + tok)
        self.assertEqual(st, 200)
        self.assertIn('<span class="cat">未分类</span>', raw.decode("utf-8"))
        self.assertEqual(self.tool("read", {"id": it["id"]})[1]["note"]["cat_name"], "未分类")
        self.assertEqual(self.tool("list", {})[0], 200)
        self.assertEqual(self.js("GET", "/api/jot/cats")[0], 200)
        st, r = self.js("POST", "/api/handoff", {"plugin": "notes", "agent": self.aid, "text": "x",
                                                 "objects": [{"type": "note", "id": it["id"]}]})
        self.assertEqual(st, 200, r)
        g = self.save(id=it["id"], rev=r and self.js("GET", "/api/jot/get?id=" + it["id"])[1]["item"]["rev"],
                      cat="c-deadbeef", body="原样保存")
        self.assertEqual(g["cat"], "c-deadbeef")                    # 原样保存不报错
        g = self.save(id=it["id"], rev=g["rev"], cat="diary", body="归到日记")
        self.assertEqual((g["cat"], g["cat_name"]), ("diary", "日记"))
        # 分类字段不是字符串 / 是 work 的普通随手记：当坏文件跳过，不报错
        d["cat"] = 123
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f)
        self.assertEqual(self.js("GET", "/api/jot/list")[0], 200)

    def test_concurrent_cat_changes(self):
        res = []

        def add(i):
            res.append(self.js("POST", "/api/jot/cats", {"action": "add", "name": "并发%d" % i}))
        ts = [threading.Thread(target=add, args=(i,)) for i in range(20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(st for st, _ in res), [200] * 20)
        cs = self.cats()
        self.assertEqual(len(cs), 25)                                   # 一个不丢
        self.assertEqual(len({c["id"] for c in cs}), 25)
        # 同名并发：只有一个成功
        res2 = []
        ts = [threading.Thread(target=lambda: res2.append(self.js("POST", "/api/jot/cats", {"action": "add", "name": "同名"})[0]))
              for _ in range(5)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(res2), [200] + [400] * 4)
        # 删分类（迁移）同时往这个分类里新建：结束后没有一篇挂在已删的分类上
        a = cs[5]["id"]
        for i in range(5):
            self.save(cat=a, body="旧 %d" % i)
        out = []

        def writer(i):
            out.append(self.js("POST", "/api/jot/save", {"cat": a, "body": "新 %d" % i})[0])

        def deleter():
            out.append(("del", self.js("POST", "/api/jot/cats", {"action": "delete", "id": a, "to": "idea"})[0]))
        ts = [threading.Thread(target=writer, args=(i,)) for i in range(10)] + [threading.Thread(target=deleter)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertIn(("del", 200), out)
        ok = len([x for x in out if x == 200])
        self.assertEqual(len([x for x in out if x == 400]), 10 - ok)
        self.assertEqual(self.js("GET", "/api/jot/list?q=%E6%96%B0")[1]["total"], ok)      # 新
        self.assertEqual(self.js("GET", "/api/jot/list?cat=idea")[1]["total"], 5 + ok)
        self.assertFalse([d for d in core.all_notes() if d["cat"] == a])
        # 改名、排序并发：文件始终是合法的完整列表
        ids = [c["id"] for c in self.cats()]
        ts = [threading.Thread(target=lambda i=i: self.js("POST", "/api/jot/cats", {"action": "rename", "id": ids[i], "name": "改%d" % i}))
              for i in range(10)] + [threading.Thread(target=lambda i=i: self.js("POST", "/api/jot/cats", {"action": "move", "id": ids[i], "delta": 1}))
                                     for i in range(10, 20)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        with open(os.path.join(core.root(), "cats.json"), encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(sorted(c["id"] for c in raw), sorted(ids))
        self.assertEqual(sorted(c["name"] for c in raw if c["name"].startswith("改")), sorted("改%d" % i for i in range(10)))
        self.assertFalse([n for n in os.listdir(core.root()) if n.endswith(".tmp")])

    def test_login_required(self):
        for path in ("/api/jot/cats", "/api/jot/tags"):
            self.assertEqual(self.req("GET", path, auth=False)[0], 401, path)
        for path, body in (("/api/jot/cats", {"action": "add", "name": "x"}), ("/api/jot/tags", {"action": "delete", "tag": "x"})):
            self.assertEqual(self.req("POST", path, body, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, body, xwb=False)[0], 403, path)
        self.assertEqual([c["id"] for c in self.cats()], [k for k, _ in core.DEFAULT_CATS])


class TagsManageTest(NotesBase):
    def tags(self):
        st, r = self.js("GET", "/api/jot/tags")
        self.assertEqual(st, 200)
        return dict(r["tags"])

    def tpost(self, code=200, **p):
        st, r = self.js("POST", "/api/jot/tags", p)
        self.assertEqual(st, code, (p, r))
        return r

    def get(self, iid):
        return self.js("GET", "/api/jot/get?id=" + iid)[1]["item"]

    def test_rename_merge_delete_incl_work_records(self):
        n1 = self.save(body="一", tags="读书 产品")
        n2 = self.save(body="二", tags="读书")
        n3 = self.save(body="三", tags="生活")
        w = self.save(cat="work", body="报价", tags="读书 报价")
        self.assertEqual(self.tags(), {"读书": 3, "产品": 1, "生活": 1, "报价": 1})
        # 改名：普通随手记 + 工作记录附加信息都改；版本号 +1；工作记录正文不动
        r = self.tpost(action="rename", tag="读书", to="阅读")
        self.assertEqual(r["changed"], 3)
        self.assertEqual(dict(r["tags"])["阅读"], 3)
        self.assertEqual(self.get(n1["id"])["tags"], ["阅读", "产品"])
        self.assertEqual(self.get(n1["id"])["rev"], n1["rev"] + 1)
        self.assertEqual(self.get(w["id"])["tags"], ["阅读", "报价"])
        self.assertEqual(self.get(w["id"])["body"], "报价")
        self.assertEqual(self.get(n3["id"])["rev"], n3["rev"])        # 没这个标签的不动
        old = self.js("GET", "/api/work-records")[1]["records"][0]
        self.assertNotIn("tags", old)
        # 不分大小写
        self.save(body="四", tags="ABC")
        self.tpost(action="rename", tag="abc", to="Abc")
        self.assertIn("Abc", self.tags())
        # 合并：n1 同时有「阅读」「产品」，合并后只留一个
        r = self.tpost(action="rename", tag="阅读", to="产品")
        self.assertEqual(self.get(n1["id"])["tags"], ["产品"])
        self.assertEqual(self.get(n2["id"])["tags"], ["产品"])
        self.assertEqual(self.get(w["id"])["tags"], ["产品", "报价"])
        self.assertNotIn("阅读", self.tags())
        self.assertEqual(self.tags()["产品"], 3)
        # 列表的标签筛选跟着变
        self.assertEqual(self.js("GET", "/api/jot/list?tag=%E4%BA%A7%E5%93%81")[1]["total"], 3)
        # 删除：从所有文章上去掉，文章还在
        r = self.tpost(action="delete", tag="产品")
        self.assertEqual(r["changed"], 3)
        self.assertEqual(self.get(n1["id"])["tags"], [])
        self.assertEqual(self.get(w["id"])["tags"], ["报价"])
        self.assertEqual(self.js("GET", "/api/jot/list")[1]["total"], 5)
        self.assertEqual(self.tpost(action="delete", tag="不存在")["changed"], 0)
        # 打开着的编辑器拿旧版本号保存：冲突，不会把旧标签写回来
        st, r = self.js("POST", "/api/jot/save", {"id": n1["id"], "rev": n1["rev"], "cat": "idea", "body": "一", "tags": "读书 产品"})
        self.assertEqual(st, 409)
        for p in ({"action": "rename", "tag": "", "to": "x"}, {"action": "rename", "tag": "生活", "to": " # "},
                  {"action": "rename", "tag": "生活", "to": "长" * 25}, {"action": "rename", "tag": 5, "to": "x"},
                  {"action": "rename", "tag": "生活"}, {"action": "nope", "tag": "生活"}, {"action": "delete"}):
            self.tpost(400, **p)
        self.assertEqual(self.tags()["生活"], 1)

    def test_concurrent_tag_changes_and_saves(self):
        ids = [self.save(body="n%d" % i, tags="甲 乙")["id"] for i in range(12)]
        res = []

        def ren():
            res.append(self.js("POST", "/api/jot/tags", {"action": "rename", "tag": "甲", "to": "丙"})[0])

        def dl():
            res.append(self.js("POST", "/api/jot/tags", {"action": "delete", "tag": "乙"})[0])

        def new(i):
            res.append(self.js("POST", "/api/jot/save", {"cat": "idea", "body": "并发 %d" % i, "tags": "丁"})[0])
        ts = [threading.Thread(target=ren), threading.Thread(target=dl)] + [threading.Thread(target=new, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(res, [200] * 10)
        for iid in ids:
            self.assertEqual(self.get(iid)["tags"], ["丙"])
        self.assertEqual(self.tags(), {"丙": 12, "丁": 8})
        self.assertFalse([n for n in os.listdir(os.path.join(core.root(), "items")) if n.endswith(".tmp")])


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 playwright 和 chromium")
class NotesBrowserTest(NotesBase):
    def test_desktop_and_mobile_flow(self):
        self.nav_on()
        with patch("wbcore.handler.navidrome_json", side_effect=lambda ep, params=None, timeout=18: (
                {"searchResult3": {"song": [dict(SONG)]}}, None)):
            with sync_playwright() as pw:
                br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
                for vw, vh, mobile in ((1280, 860, False), (390, 844, True)):
                    ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                    ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                    pg = ctx.new_page()
                    errs = []
                    pg.on("pageerror", lambda e: errs.append(str(e)))
                    pg.goto("http://127.0.0.1:%d/?mode=notes&_wb_player_frame=1" % self.port)
                    pg.wait_for_selector(".nb-empty, .nb-item")
                    # 快速记一条：Ctrl+S
                    pg.fill("#nbQuick", "浏览器里写的灵感 %d" % vw)
                    pg.press("#nbQuick", "Control+s")
                    pg.wait_for_selector(".nb-item:has-text('浏览器里写的灵感 %d')" % vw)
                    # 编辑器：写标题、正文、自动保存
                    pg.click(".nb-item:has-text('浏览器里写的灵感 %d') [data-act=open] >> nth=0" % vw)
                    pg.wait_for_selector("#nbEdMask.open #nbEdSt.ok")
                    pg.fill("#nbEdTitle", "分享测试 %d" % vw)
                    pg.fill("#nbEdBody", "## 小标题\n\n正文 **加粗**")
                    pg.wait_for_function("document.getElementById('nbEdSt').textContent.indexOf('已保存')===0", timeout=8000)
                    if mobile:
                        pg.click(".nb-mtabs a[data-pane=pv]")
                    pg.wait_for_selector("#nbEdPv strong")
                    # 配乐
                    pg.click("#nbSongBtn")
                    pg.wait_for_selector("#nbSgMask.open .nb-sg")
                    pg.click("#nbSgList .nb-sg >> nth=0")
                    pg.wait_for_selector("#nbEdSong:not([hidden])")
                    # 分享
                    pg.click("#nbEdShare")
                    pg.wait_for_selector("#nbShMask.open #nbShOn")
                    pg.click("#nbShOn")
                    pg.wait_for_selector("#nbShUrl")
                    pg.wait_for_selector("#nbShQr svg")
                    url = pg.input_value("#nbShUrl")
                    self.assertIn("/n/", url)
                    over = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    self.assertLessEqual(over, 0, "横向溢出 %s" % vw)
                    # 公开页（不带登录）
                    pctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                    pp = pctx.new_page()
                    perrs = []
                    pp.on("pageerror", lambda e: perrs.append(str(e)))
                    pp.goto(url)
                    pp.wait_for_selector("h1")
                    self.assertEqual(pp.inner_text("h1"), "分享测试 %d" % vw)
                    self.assertEqual(pp.locator("audio").count(), 1)
                    self.assertTrue(pp.is_visible(".music"))
                    self.assertEqual(pp.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                    self.assertEqual(perrs, [])
                    pctx.close()
                    pg.click("#nbShMask [data-close]")
                    pg.click("#nbEdDone")
                    pg.wait_for_function("!document.getElementById('nbEdMask').classList.contains('open')")
                    self.assertEqual(errs, [])
                    ctx.close()
                br.close()

    def test_manage_cats_tags_and_tag_chips(self):
        """管理弹窗：加分类 → chip/快速记/编辑器都出现；改名、排序、删除（迁移）；标签改名；编辑器点已有标签 chip。"""
        self.save(cat="idea", title="旧灵感", body="x", tags="读书")
        self.save(cat="work", body="工作", tags="报价")
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            for vw, vh, mobile in ((1280, 860, False), (390, 844, True)):
                ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto("http://127.0.0.1:%d/?mode=notes&_wb_player_frame=1" % self.port)
                pg.wait_for_selector(".nb-item")
                over = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
                name = "学习笔记%d" % vw
                pg.click("#nbManage")
                pg.wait_for_selector("#nbMgMask.open .nb-mg-row")
                pg.fill("#nbMgNew", name)
                pg.press("#nbMgNew", "Enter")
                pg.wait_for_selector("#nbMgBody .nb-mg-row:has-text('%s')" % name)
                pg.wait_for_selector("#nbCats .chip:has-text('%s')" % name)
                pg.wait_for_selector(".nb-qc:has-text('%s')" % name)
                self.assertLessEqual(pg.evaluate(over), 0, "管理弹窗横向溢出 %s" % vw)
                # 上移一位
                row = "#nbMgBody .nb-mg-row:has-text('%s')" % name
                before = pg.eval_on_selector_all("#nbMgBody .nb-mg-row", "rs => rs.map(r => r.getAttribute('data-id'))")
                pg.click(row + " [data-mg=up]")
                pg.wait_for_function("(n) => { var r = document.querySelectorAll('#nbMgBody .nb-mg-row'); return r.length === n && r[r.length - 2].textContent.indexOf('工作记录') >= 0; }", arg=len(before))
                # 改名
                pg.click(row + " [data-mg=rename]")
                pg.fill("#nbMgIn", name + "改")
                pg.press("#nbMgIn", "Enter")
                pg.wait_for_selector("#nbCats .chip:has-text('%s改')" % name)
                # 标签段：改名
                pg.click(".nb-mg-tabs a[data-seg=tags]")
                pg.wait_for_selector("#nbMgBody .nb-mg-row[data-tag='读书']")
                self.assertLessEqual(pg.evaluate(over), 0)
                pg.click("#nbMgBody .nb-mg-row[data-tag='读书'] [data-mg=trename]")
                pg.fill("#nbMgIn", "阅读")
                pg.click("#nbMgBody [data-mg=tsave]")
                pg.wait_for_selector("#nbMgBody .nb-mg-row[data-tag='阅读']")
                pg.wait_for_selector("#nbTags [data-tag='阅读']")
                pg.click("#nbMgMask [data-close]")
                # 用新分类写一篇，编辑器里点已有标签 chip
                pg.click("#nbNew")
                pg.wait_for_selector("#nbEdMask.open")
                cid = pg.evaluate("(n) => { var o = document.querySelectorAll('#nbEdCat option'); for (var i = 0; i < o.length; i++) { if (o[i].textContent === n) { return o[i].value; } } return ''; }", name + "改")
                self.assertTrue(cid.startswith("c-"))
                pg.select_option("#nbEdCat", cid)
                pg.fill("#nbEdTitle", "新分类的文章 %d" % vw)
                pg.wait_for_selector("#nbEdTagPick [data-pick='阅读']")
                pg.click("#nbEdTagPick [data-pick='阅读']")
                self.assertEqual(pg.input_value("#nbEdTags"), "阅读")
                self.assertEqual(pg.locator("#nbEdTagPick [data-pick='阅读']").count(), 0)
                self.assertLessEqual(pg.evaluate(over), 0)
                pg.fill("#nbEdBody", "正文")
                pg.wait_for_function("document.getElementById('nbEdSt').textContent.indexOf('已保存')===0", timeout=8000)
                pg.click("#nbEdDone")
                pg.wait_for_function("!document.getElementById('nbEdMask').classList.contains('open')")
                pg.wait_for_selector(".nb-item:has-text('新分类的文章 %d') .nb-cat:has-text('%s改')" % (vw, name))
                # 删除这个分类：有 1 篇，搬到「灵感」
                pg.click("#nbManage")
                pg.wait_for_selector("#nbMgMask.open")
                pg.click(".nb-mg-tabs a[data-seg=cats]")
                pg.click("#nbMgBody .nb-mg-row[data-id='%s'] [data-mg=del]" % cid)
                pg.wait_for_selector("#nbCfMask.open #nbMgTo")
                pg.select_option("#nbMgTo", "idea")
                pg.click("#nbCfOk")
                pg.wait_for_function("(c) => !document.querySelector('#nbMgBody .nb-mg-row[data-id=\"' + c + '\"]')", arg=cid)
                pg.wait_for_function("(c) => !document.querySelector('#nbCats .chip[data-cat=\"' + c + '\"]')", arg=cid)
                self.assertEqual(pg.locator("#nbMgBody .nb-mg-row[data-id=work] [data-mg=del]").count(), 0)   # 工作记录没有删除按钮
                pg.click("#nbMgMask [data-close]")
                pg.wait_for_selector(".nb-item:has-text('新分类的文章 %d') .nb-cat:has-text('灵感')" % vw)
                self.assertEqual(errs, [])
                # 标签改回来，下一轮（手机）再测
                self.js("POST", "/api/jot/tags", {"action": "rename", "tag": "阅读", "to": "读书"})
                ctx.close()
            br.close()


# ---------------- 插入音视频 / 链接嵌入 / 代码块（2026-11-28） ----------------
from packs.notes import embed as notes_embed, media as notes_media  # noqa: E402

MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + bytes(range(256)) * 20      # 文件头是 ID3 的「音频」
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + bytes(range(256)) * 30
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 3000
OLD_CORPUS = [
    "# 标题\n\n正文 **粗体** *斜体* ~~删~~ `code` [链接](https://example.com) https://a.b/c\n\n> 引用\n> 第二行\n\n- a\n- [x] b\n  - c\n\n1. one\n2. two\n\n---\n\n| a | b |\n|:-|-:|\n| 1 | 2 |",
    "```js\nconst a = `x` + '<b>';\nif (a) { alert(\"</script>\") }\n```\n\n~~~\nplain <tag>\n~~~\n\n````py\n```\nnested\n```\n````",
    "![图](/api/jot/img?id=" + "a" * 32 + ")\n文字 ::audio 不是媒体\n::audio[x](y) 后面有字\n::foo[x](/api/jot/media?id=" + "b" * 32 + ")",
    "<script>alert(1)</script>\n[x](javascript:alert(1))\n<img src=x onerror=alert(1)>",
]
# 上面几段用改动前（31aa41d）的 md.py 渲染出来的结果，逐字比对
OLD_HTML = [
    "<h2>标题</h2><p>正文 <strong>粗体</strong> <em>斜体</em> <del>删</del> <code>code</code> <a href=\"https://example.com\" rel=\"noopener noreferrer nofollow ugc\" target=\"_blank\">链接</a> <a href=\"https://a.b/c\" rel=\"noopener noreferrer nofollow ugc\" target=\"_blank\">https://a.b/c</a></p><blockquote><p>引用<br>第二行</p></blockquote><ul><li>a</li><li><span class=\"md-task\">☑</span> b<ul><li>c</li></ul></li></ul><ol><li>one</li><li>two</li></ol><hr><div class=\"md-table\"><table><thead><tr><th class=\"al-l\">a</th><th class=\"al-r\">b</th></tr></thead><tbody><tr><td class=\"al-l\">1</td><td class=\"al-r\">2</td></tr></tbody></table></div>",
    "<pre><code class=\"lang-js\">const a = `x` + &#39;&lt;b&gt;&#39;;\nif (a) { alert(&quot;&lt;/script&gt;&quot;) }</code></pre><pre><code>plain &lt;tag&gt;</code></pre><pre><code class=\"lang-py\">```\nnested\n```</code></pre>",
    "<p><img src=\"/api/jot/img?id=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\" alt=\"图\" loading=\"lazy\" decoding=\"async\"><br>文字 ::audio 不是媒体<br>::audiox 后面有字<br>::foox</p>",
    "<p>&lt;script&gt;alert(1)&lt;/script&gt;<br>[x](javascript:alert(1))<br>&lt;img src=x onerror=alert(1)&gt;</p>",
]


def _tags(html):
    """解析 HTML，返回 [(标签, [(属性, 值)…])]，检查渲染结果里有没有多出来的标签/事件属性。"""
    from html.parser import HTMLParser
    out = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            out.append((tag, attrs))
    P().feed(html)
    return out


class MediaBase(NotesBase):
    def minit(self, kind, name, size, owner="", **kw):
        return self.js("POST", "/api/jot/media/init", {"kind": kind, "name": name, "size": size, "owner": owner}, **kw)

    def mchunk(self, uid, offset, data, **kw):
        return self.js("POST", "/api/jot/media/chunk?uid=%s&offset=%d" % (uid, offset), data,
                       headers={"Content-Type": "application/octet-stream"}, **kw)

    def mupload(self, kind, name, data, owner="", chunk=None):
        st, r = self.minit(kind, name, len(data), owner)
        self.assertEqual(st, 200, r)
        uid, off, step = r["uid"], 0, chunk or len(data)
        while off < len(data):
            st, r = self.mchunk(uid, off, data[off:off + step])
            if st != 200:
                return st, r
            off += min(step, len(data) - off)
        return st, r

    def media_files(self):
        d = os.path.join(core.root(), "img")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []


class MediaUploadTest(MediaBase):
    def test_upload_audio_video_and_markdown(self):
        it = self.save(title="媒体", body="x")
        st, r = self.mupload("audio", "我的<歌>.mp3", MP3, it["id"])
        self.assertEqual(st, 200, r)
        self.assertTrue(r["done"])
        self.assertEqual((r["kind"], r["mime"]), ("audio", "audio/mpeg"))
        self.assertEqual(r["markdown"], "::audio[我的歌](/api/jot/media?id=%s)" % r["id"])
        m = core.img_meta(r["id"])
        self.assertEqual((m["owner"], m["kind"], m["size"]), (it["id"], "audio", len(MP3)))
        self.assertEqual(os.stat(core.img_path(r["id"])).st_mode & 0o777, 0o600)
        st, r2 = self.mupload("video", "clip.MP4", MP4, it["id"], chunk=1000)     # 分块
        self.assertEqual((st, r2["mime"]), (200, "video/mp4"), r2)
        st, r3 = self.mupload("video", "a.webm", WEBM)
        self.assertEqual((st, r3["mime"]), (200, "video/webm"), r3)
        self.assertIsNone(core.img_meta(r3["id"])["owner"])
        st, r4 = self.mupload("video", "a.mov", b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 100)
        self.assertEqual((st, r4["mime"]), (200, "video/quicktime"), r4)
        for name, data, mime in (("a.flac", b"fLaC" + b"\x00" * 50, "audio/flac"), ("a.ogg", b"OggS" + b"\x00" * 50, "audio/ogg"),
                                 ("a.wav", b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * 40, "audio/wav"),
                                 ("a.m4a", b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 40, "audio/mp4"),
                                 ("a.aac", b"\xff\xf1\x50\x80" + b"\x00" * 50, "audio/aac")):
            st, rr = self.mupload("audio", name, data)
            self.assertEqual((st, rr.get("mime")), (200, mime), (name, rr))
        self.assertFalse([n for n in self.media_files() if n.endswith(".part") or n.endswith(".up")])

    def test_type_validation(self):
        for kind, name in (("audio", "x.exe"), ("audio", "x.mp4"), ("video", "x.mp3"), ("video", "x"), ("image", "x.png"),
                           ("audio", "x.svg")):
            st, r = self.minit(kind, name, 100)
            self.assertEqual(st, 400, (kind, name, r))
        # 扩展名对、内容不对：收齐后按文件头校验，删掉
        st, r = self.mupload("audio", "fake.mp3", b"<html><script>alert(1)</script>" + b" " * 100)
        self.assertEqual(st, 400, r)
        self.assertIn("不是支持的音频格式", r["msg"])
        st, r = self.mupload("video", "fake.mp4", MP3)
        self.assertEqual(st, 400, r)
        self.assertEqual(self.media_files(), [])
        for bad in (0, -5, "abc", None):
            self.assertEqual(self.minit("audio", "a.mp3", bad)[0], 400)

    def test_size_limits(self):
        st, r = self.minit("audio", "a.mp3", 50 * 1024 * 1024 + 1)
        self.assertEqual(st, 413, r)
        self.assertIn("50 MB", r["msg"])
        self.assertEqual(self.minit("audio", "a.mp3", 50 * 1024 * 1024)[0], 200)
        st, r = self.minit("video", "a.mp4", 300 * 1024 * 1024 + 1)
        self.assertEqual(st, 413, r)
        self.assertIn("300 MB", r["msg"])
        self.assertEqual(self.minit("video", "a.mp4", 300 * 1024 * 1024)[0], 200)
        # 比声明的多、分块超 16MB
        st, r = self.minit("audio", "a.mp3", 10)
        self.assertEqual(self.mchunk(r["uid"], 0, MP3)[0], 400)
        st, hd, raw = self.req("POST", "/api/jot/media/chunk?uid=%s&offset=0" % r["uid"], b"",
                               headers={"Content-Type": "application/octet-stream", "Content-Length": str(17 * 1024 * 1024)})
        self.assertEqual(st, 400)

    def test_disk_low(self):
        with patch.object(notes_media, "disk_free", return_value=900 * 1024 * 1024):
            st, r = self.minit("audio", "a.mp3", 1000)
        self.assertEqual(st, 507, r)
        self.assertIn("1 GB", r["msg"])
        self.assertTrue(r.get("disk"))
        with patch.object(notes_media, "disk_free", return_value=1024 * 1024 * 1024 + 40 * 1024 * 1024):
            self.assertEqual(self.minit("audio", "a.mp3", 40 * 1024 * 1024)[0], 200)
            self.assertEqual(self.minit("audio", "a.mp3", 50 * 1024 * 1024)[0], 507)   # 算上这个文件剩不到 1GB
        st, r = self.minit("audio", "a.mp3", len(MP3))
        with patch.object(notes_media, "disk_free", return_value=10):
            st2, r2 = self.mchunk(r["uid"], 0, MP3)
        self.assertEqual(st2, 507, r2)

    def test_auth_and_xwb(self):
        st, r = self.minit("audio", "a.mp3", 10, auth=False)
        self.assertEqual(st, 401)
        st, r = self.minit("audio", "a.mp3", 10, xwb=False)
        self.assertEqual(st, 403)
        st, r = self.minit("audio", "a.mp3", len(MP3))
        uid = r["uid"]
        self.assertEqual(self.mchunk(uid, 0, MP3, auth=False)[0], 401)
        self.assertEqual(self.mchunk(uid, 0, MP3, xwb=False)[0], 403)
        self.assertEqual(self.req("GET", "/api/jot/media/status?uid=" + uid, auth=False)[0], 401)
        st, r = self.mchunk(uid, 0, MP3)
        self.assertEqual(st, 200)
        self.assertEqual(self.req("GET", "/api/jot/media?id=" + r["id"], auth=False)[0], 401)
        self.assertEqual(self.js("POST", "/api/jot/embed", {"url": "https://youtu.be/dQw4w9WgXcQ"}, xwb=False)[0], 403)

    def test_resume_and_offset(self):
        st, r = self.minit("video", "v.mp4", len(MP4))
        uid = r["uid"]
        self.assertEqual(self.mchunk(uid, 0, MP4[:3000])[1]["received"], 3000)
        st, r = self.js("GET", "/api/jot/media/status?uid=" + uid)
        self.assertEqual((st, r["received"], r["size"]), (200, 3000, len(MP4)))
        st, r = self.mchunk(uid, 100, MP4[100:200])        # 进度对不上
        self.assertEqual((st, r["received"]), (409, 3000))
        st, r = self.mchunk(uid, 3000, MP4[3000:])
        self.assertEqual(st, 200, r)
        st, hd, raw = self.req("GET", "/api/jot/media?id=" + r["id"])
        self.assertEqual(raw, MP4)
        self.assertEqual(self.js("GET", "/api/jot/media/status?uid=" + uid)[0], 404)
        self.assertEqual(self.js("GET", "/api/jot/media/status?uid=../x")[0], 404)

    def test_concurrent_uploads(self):
        it = self.save(body="并发")
        res, lk = [], threading.Lock()

        def go(i):
            data = (MP3 if i % 2 == 0 else MP4) + str(i).encode() * 50
            st, r = self.mupload("audio" if i % 2 == 0 else "video", "f%d.%s" % (i, "mp3" if i % 2 == 0 else "mp4"),
                                 data, it["id"], chunk=1500)
            with lk:
                res.append((st, r.get("id"), data))
        ts = [threading.Thread(target=go, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual([x[0] for x in res], [200] * 8)
        self.assertEqual(len({x[1] for x in res}), 8)
        for st, mid, data in res:
            with open(core.img_path(mid), "rb") as f:
                self.assertEqual(f.read(), data)
        self.assertFalse([n for n in self.media_files() if n.endswith(".part") or n.endswith(".up")])

    def test_claim_delete_and_cleanup(self):
        st, r = self.mupload("audio", "a.mp3", MP3)          # 新文章还没存：没归属
        st, v = self.mupload("video", "v.mp4", MP4)
        self.assertIsNone(core.img_meta(r["id"])["owner"])
        it = self.save(body="开头\n" + r["markdown"] + "\n" + v["markdown"])
        self.assertEqual(core.img_meta(r["id"])["owner"], it["id"])
        self.assertEqual(core.img_meta(v["id"])["owner"], it["id"])
        # 别的文章引用同一个：不会被认领过去
        other = self.save(body=r["markdown"])
        self.assertEqual(core.img_meta(r["id"])["owner"], it["id"])
        st, r2 = self.mupload("audio", "b.mp3", MP3, it["id"])
        self.assertEqual(self.js("POST", "/api/jot/delete", {"id": it["id"]})[0], 200)
        for mid in (r["id"], v["id"], r2["id"]):
            self.assertIsNone(core.img_meta(mid))
            self.assertFalse(os.path.exists(core.img_path(mid)))
        self.assertTrue(self.js("GET", "/api/jot/get?id=" + other["id"])[1]["ok"])
        # 工作记录也能插入，正文上限 8000 不变
        st, a = self.mupload("audio", "w.mp3", MP3)
        w = self.save(cat="work", body="工作\n" + a["markdown"])
        self.assertEqual(core.img_meta(a["id"])["owner"], w["id"])
        st, rr = self.js("POST", "/api/jot/save", {"cat": "work", "body": "x" * 8001})
        self.assertEqual(st, 400)
        self.assertEqual(self.js("POST", "/api/jot/delete", {"id": w["id"]})[0], 200)
        self.assertIsNone(core.img_meta(a["id"]))
        # 清理：没归属超过 2 天、上传了一半超过 1 小时
        st, old = self.mupload("audio", "old.mp3", MP3)
        st, half = self.minit("video", "h.mp4", 10000)
        self.mchunk(half["uid"], 0, MP4[:100])
        later = time.time() + 3 * 86400
        for n in os.listdir(os.path.join(core.root(), "img")):
            os.utime(os.path.join(core.root(), "img", n), (later - 7200, later - 7200))
        core.cleanup(now=later)
        self.assertIsNone(core.img_meta(old["id"]))
        self.assertFalse([n for n in self.media_files() if n.startswith(half["uid"])])

    def test_img_endpoints_refuse_media(self):
        it = self.save(body="x")
        st, r = self.mupload("audio", "a.mp3", MP3, it["id"])
        self.assertEqual(self.req("GET", "/api/jot/img?id=" + r["id"])[0], 404)
        self.assertEqual(self.js("POST", "/api/jot/cover", {"id": it["id"], "img": r["id"]})[0], 400)


class MediaPlayTest(MediaBase):
    def _shared(self, body_extra="", kind="audio", name="a.mp3", data=MP3):
        it = self.save(title="有媒体", body="x")
        st, r = self.mupload(kind, name, data, it["id"])
        self.assertEqual(st, 200, r)
        it = self.save(id=it["id"], title="有媒体", body="正文\n\n" + r["markdown"] + "\n" + body_extra)
        return it, r["id"], self.share(it["id"])

    def test_range_logged_in(self):
        st, r = self.mupload("video", "v.mp4", MP4)
        mid = r["id"]
        st, hd, raw = self.req("GET", "/api/jot/media?id=" + mid)
        self.assertEqual((st, raw, hd["content-type"]), (200, MP4, "video/mp4"))
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertEqual(hd["accept-ranges"], "bytes")
        self.assertIn("sandbox", hd["content-security-policy"])
        st, hd, raw = self.req("GET", "/api/jot/media?id=" + mid, headers={"Range": "bytes=10-99"})
        self.assertEqual((st, raw, hd["content-range"]), (206, MP4[10:100], "bytes 10-99/%d" % len(MP4)))
        st, hd, raw = self.req("GET", "/api/jot/media?id=" + mid, headers={"Range": "bytes=-16"})
        self.assertEqual((st, raw), (206, MP4[-16:]))
        st, hd, raw = self.req("GET", "/api/jot/media?id=" + mid, headers={"Range": "bytes=999999-"})
        self.assertEqual((st, hd["content-range"]), (416, "bytes */%d" % len(MP4)))
        self.assertEqual(self.req("GET", "/api/jot/media?id=" + mid, headers={"Range": "lines=1-2"})[0], 200)
        self.assertEqual(self.req("GET", "/api/jot/media?id=" + "0" * 32)[0], 404)
        self.assertEqual(self.req("GET", "/api/jot/media?id=../../etc")[0], 404)

    def test_public_only_this_note(self):
        it, mid, tok = self._shared()
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn('<audio controls preload="none" src="/n/%s/media/%s">' % (tok, mid), page)
        self.assertNotIn("autoplay", page)
        self.assertNotIn("/api/jot/media", page)
        st, hd, raw = self.pub("/n/%s/media/%s" % (tok, mid), headers={"Range": "bytes=0-9"})
        self.assertEqual((st, raw), (206, MP3[:10]))
        self.assertEqual(hd["x-content-type-options"], "nosniff")
        self.assertEqual(hd["cache-control"], "private, no-store")
        # 另一篇的 token 拿这个 id：404；这篇的 token 拿别篇的 id：404
        o, omid, otok = self._shared()
        self.assertEqual(self.pub("/n/%s/media/%s" % (otok, mid))[0], 404)
        self.assertEqual(self.pub("/n/%s/media/%s" % (tok, omid))[0], 404)
        self.assertEqual(self.pub("/n/%s/media/%s" % (tok, "f" * 32))[0], 404)
        self.assertEqual(self.pub("/n/%s/media/%s" % ("Z" * 32, mid))[0], 404)
        # 归属本篇但正文里已删掉引用：404
        st, extra = self.mupload("audio", "b.mp3", MP3, it["id"])
        self.assertEqual(self.pub("/n/%s/media/%s" % (tok, extra["id"]))[0], 404)
        # 关掉分享：全部 404；重新打开换了 token，旧 token 还是 404
        self.js("POST", "/api/jot/share", {"id": it["id"], "on": False})
        self.assertEqual(self.pub("/n/%s/media/%s" % (tok, mid))[0], 404)
        tok2 = self.share(it["id"])
        self.assertEqual(self.pub("/n/%s/media/%s" % (tok, mid))[0], 404)
        self.assertEqual(self.pub("/n/%s/media/%s" % (tok2, mid))[0], 200)

    def test_public_video_and_song(self):
        self.nav_on()
        it, mid, tok = self._shared(body_extra="::audio[晴天](song:s1)\n::embed[MV](https://www.bilibili.com/video/BV1xx411c7mD?spm=x&vd_source=y)",
                                    kind="video", name="v.mp4", data=MP4)
        page = self.pub("/n/" + tok)[2].decode("utf-8")
        self.assertIn('<video controls preload="metadata" playsinline src="/n/%s/media/%s">' % (tok, mid), page)
        self.assertIn('src="/n/%s/song/s1"' % tok, page)
        self.assertNotIn(ND_HOST, page)
        st, hd, raw = self.pub("/n/%s/song/s1" % tok, headers={"Range": "bytes=0-99"})
        self.assertEqual((st, raw), (206, AUDIO[:100]))
        self.assertNotIn(ND_HOST, json.dumps(hd))
        self.assertEqual(self.pub("/n/%s/song/s2" % tok)[0], 404)          # 正文里没有的歌
        self.assertEqual(self.pub("/n/%s/song/..%%2f" % tok)[0], 404)
        # Navidrome 连不上：这一块不显示，页面照常
        music.forget()
        self.nd.down = True
        st, hd, raw = self.pub("/n/" + tok)
        page = raw.decode("utf-8")
        self.assertEqual(st, 200)
        self.assertNotIn("/song/s1", page)
        self.assertIn("<video", page)
        self.assertNotIn("song:s1", page)

    def test_csp_frame_src_only_used_hosts(self):
        it = self.save(title="嵌入", body="::embed[](https://youtu.be/dQw4w9WgXcQ)\n\n::embed[歌](https://music.163.com/#/song?id=186016)")
        tok = self.share(it["id"])
        st, hd, raw = self.pub("/n/" + tok)
        csp = hd["content-security-policy"]
        self.assertIn("frame-src https://music.163.com https://www.youtube.com;", csp)
        self.assertNotIn("bilibili", csp)
        page = raw.decode("utf-8")
        self.assertIn('src="https://www.youtube.com/embed/dQw4w9WgXcQ"', page)
        self.assertIn('sandbox="allow-scripts allow-same-origin allow-presentation allow-popups"', page)
        self.assertIn('referrerpolicy="strict-origin-when-cross-origin"', page)
        self.assertNotIn("youtu.be", page)          # 用户给的地址不进页面
        plain_ = self.save(title="无嵌入", body="字")
        st, hd, raw = self.pub("/n/" + self.share(plain_["id"]))
        self.assertNotIn("frame-src", hd["content-security-policy"])

    def test_preview_render_endpoint(self):
        st, r = self.mupload("audio", "a.mp3", MP3)
        st, out = self.js("POST", "/api/jot/render", {"body": r["markdown"] + "\n::audio[歌](song:s1)\n::video[丢了](/api/jot/media?id=" + "c" * 32 + ")"})
        html = out["html"]
        self.assertIn('src="/api/jot/media?id=%s"' % r["id"], html)
        self.assertIn('src="/api/player/stream?id=s1"', html)
        self.assertIn('<p class="md-nomedia">[视频：丢了]</p>', html)


class EmbedTest(MediaBase):
    def test_whitelist_parse(self):
        ok = {
            "https://www.bilibili.com/video/BV1xx411c7mD": "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&page=1&autoplay=0",
            "https://m.bilibili.com/video/BV1xx411c7mD?p=3&spm_id_from=a.b&vd_source=zzz": "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&page=3&autoplay=0",
            "https://www.bilibili.com/video/av170001/": "https://player.bilibili.com/player.html?aid=170001&page=1&autoplay=0",
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1&index=2&feature=share": "https://www.youtube.com/embed/dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?si=abc&t=90": "https://www.youtube.com/embed/dQw4w9WgXcQ?start=90",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ": "https://www.youtube.com/embed/dQw4w9WgXcQ",
            "https://v.qq.com/x/cover/mzc00200abcdefg/a0047abcdef.html?ptag=x": "https://v.qq.com/txp/iframe/player.html?vid=a0047abcdef",
            "https://v.qq.com/x/page/a0047abcdef.html": "https://v.qq.com/txp/iframe/player.html?vid=a0047abcdef",
            "https://v.youku.com/v_show/id_XNTk5NjY0NjE2OA==.html?spm=a2h0c": "https://player.youku.com/embed/XNTk5NjY0NjE2OA==",
            "https://music.163.com/#/song?id=186016&userid=1": "https://music.163.com/outchain/player?type=2&id=186016&auto=0&height=66",
            "http://music.163.com/song?id=186016": "https://music.163.com/outchain/player?type=2&id=186016&auto=0&height=66",
            "https://y.qq.com/n/ryqq/songDetail/0039MnYb0qxYhV?from=x": "https://i.y.qq.com/n2/m/outchain/player/index.html?songmid=0039MnYb0qxYhV&songtype=0",
            "https://i.y.qq.com/v8/playsong.html?songid=102065756&source=yqq": "https://i.y.qq.com/n2/m/outchain/player/index.html?songid=102065756&songtype=0",
        }
        for u, want in ok.items():
            e = notes_embed.parse(u)
            self.assertIsNotNone(e, u)
            self.assertEqual(e["embed"], want, u)
            self.assertEqual(notes_embed.parse(e["canon"])["embed"], want, e["canon"])   # 标准地址再解析一样
            self.assertIn(e["frame"], notes_embed.FRAME_HOSTS.values())
        bad = ["javascript:alert(1)", "JavaScript://www.youtube.com/%0aalert(1)", "data:text/html,<script>",
               "https://evil.com/video/BV1xx411c7mD", "https://www.bilibili.com.evil.com/video/BV1xx411c7mD",
               "https://evilbilibili.com/video/BV1xx411c7mD", "https://www.youtube.com@evil.com/watch?v=dQw4w9WgXcQ",
               "https://www.youtube.com:8443/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ\"onload=x",
               "https://www.youtube.com/watch?v=<script>", "https://www.youtube.com/watch?v=short",
               "https://www.bilibili.com/video/BV1xx411c7mD/../../x", "https://www.bilibili.com/video/BV1xx", "//youtu.be/dQw4w9WgXcQ",
               "ftp://youtu.be/dQw4w9WgXcQ", "https://b23.tv/abcd", "https://music.163.com/#/playlist?id=1",
               "https://music.163.com/#/song?id=abc", "https://v.qq.com/x/page/../../a.html", "https://player.youku.com/embed/<x>",
               "https://www.youtube.com/watch?v=dQw4w9WgXcQ x", "", None, 123, "https://" + "a" * 3000]
        for u in bad:
            self.assertIsNone(notes_embed.parse(u), u)
        st, r = self.js("POST", "/api/jot/embed", {"url": "https://youtu.be/dQw4w9WgXcQ?t=1m5s"})
        self.assertEqual((st, r["embed"]["provider"], r["embed"]["canon"]), (200, "youtube", "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=65"))
        self.assertEqual(self.js("POST", "/api/jot/embed", {"url": "javascript:alert(1)"})[0], 400)
        self.assertEqual(self.js("POST", "/api/jot/embed", {"url": ["x"]})[0], 400)

    def test_unrecognized_shows_as_text(self):
        res = lambda kind, r: "/x"
        for line in ("::embed[x](https://evil.com/v)", "::embed[x](javascript:alert(1))", "::video[x](https://youtu.be/dQw4w9WgXcQ)",
                     "::audio[x](song:../../etc)", "::embed[x](https://youtu.be/dQw4w9WgXcQ) 后面有字"):
            html, _ = md.render(line, media_resolver=res)
            self.assertNotIn("<iframe", html, line)
            self.assertNotIn("<video", html, line)
            self.assertNotIn("<audio", html, line)
            self.assertNotIn('href="javascript', html, line)
            self.assertTrue(html.startswith("<p>"), html)


class MediaRenderTest(MediaBase):
    def test_media_block_escaped(self):
        res = lambda kind, r: "/m?x=\"><script>" if r[0] == "upload" else "/s"
        evil = '<img src=x onerror=alert(1)>"\'&'
        body = "::audio[%s](/api/jot/media?id=%s)\n::video[%s](/api/jot/media?id=%s)\n::embed[%s](https://youtu.be/dQw4w9WgXcQ)" % (
            evil, "a" * 32, evil, "b" * 32, evil)
        html, _ = md.render(body, media_resolver=res)
        self.assertNotIn("<img", html)
        self.assertNotIn("<script", html)
        tags = _tags(html)
        self.assertEqual({t for t, a in tags}, {"figure", "figcaption", "audio", "video", "div", "iframe"})
        self.assertFalse([a for t, a in tags if any(k.startswith("on") for k, v in a)])
        self.assertEqual(html.count("&lt;img src=x onerror=alert(1)&gt;&quot;&#39;&amp;"), 4)   # 3 个标题 + iframe title 属性
        self.assertIn('src="/m?x=&quot;&gt;&lt;script&gt;"', html)
        # 公开页：媒体块标题、外站标题都转义
        it = self.save(title="t", body=body)
        page = self.pub("/n/" + self.share(it["id"]))[2].decode("utf-8")
        self.assertNotIn("<img src=x", page)
        self.assertNotIn("onerror=alert(1)>", page)

    def test_code_block_escaped(self):
        code = "```html\n<script>alert('x')</script>\n<b>`反引号` ``两个`` ```三个</b>\n```"
        html, _ = md.render(code, media_resolver=lambda k, r: None)
        self.assertEqual(html, '<pre><code class="lang-html">&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt;\n'
                               '&lt;b&gt;`反引号` ``两个`` ```三个&lt;/b&gt;</code></pre>')
        html, _ = md.render('```js" onmouseover="x\nx\n```')
        self.assertFalse([a for t, a in _tags(html) if any(k.startswith("on") for k, v in a)], html)
        # 代码块里的媒体写法不渲染成媒体
        html, _ = md.render("```\n::embed[x](https://youtu.be/dQw4w9WgXcQ)\n```", media_resolver=lambda k, r: "/x")
        self.assertNotIn("<iframe", html)
        it = self.save(title="代码", body=code)
        page = self.pub("/n/" + self.share(it["id"]))[2].decode("utf-8")
        self.assertIn("&lt;script&gt;alert(&#39;x&#39;)&lt;/script&gt;", page)
        self.assertIn("NBCode.enhance(document)", page)        # 复制按钮/高亮脚本（nonce 内联）
        self.assertNotIn("</", public.code_js())
        self.assertNotIn("/<\\/", public.code_js())            # 正则字面量没被「</」转义弄坏
        self.assertEqual(page.count("<script nonce="), 1)

    def test_old_articles_unchanged(self):
        res = lambda s: "/api/jot/img?id=" + "a" * 32 if s.endswith("a" * 32) else None
        for src, want in zip(OLD_CORPUS, OLD_HTML):
            self.assertEqual(md.render(src, res)[0], want)
            self.assertEqual(md.render(src, res, media_resolver=lambda k, r: "/x")[0], want)
        self.assertEqual(md.plain(OLD_CORPUS[0], 60), md.plain(OLD_CORPUS[0], 60))
        self.assertEqual(md.plain("a\n::video[片子](/api/jot/media?id=%s)\nb" % ("a" * 32)), "a [视频：片子] b")
        # 旧文章（没有媒体）的公开页不多 frame-src、不多播放器
        it = self.save(title="旧", body=OLD_CORPUS[0])
        st, hd, raw = self.pub("/n/" + self.share(it["id"]))
        self.assertIn(OLD_HTML[0], raw.decode("utf-8"))
        self.assertNotIn("frame-src", hd["content-security-policy"])
        self.assertNotIn("<audio", raw.decode("utf-8"))

    def test_agent_read_media_text(self):
        self.nav_on()
        st, a = self.mupload("audio", "会议录音.mp3", MP3)
        it = self.save(title="会议", body="纪要\n" + a["markdown"] + "\n::audio[晴天 - 某歌手](song:s1)\n"
                       "::embed[发布会](https://www.bilibili.com/video/BV1xx411c7mD)\n::video[没了](/api/jot/media?id=" + "d" * 32 + ")")
        core.grant(it["id"], self.aid)
        st, r = self.tool("read", {"id": it["id"]})
        self.assertEqual(st, 200, r)
        texts = [m["text"] for m in r["note"]["media"]]
        self.assertEqual(texts[0], "音频「会议录音」（上传，MP3，%s）" % notes_media.human(len(MP3)))
        self.assertEqual(texts[1], "音频「晴天 - 某歌手」（曲库）")
        self.assertEqual(texts[2], "嵌入「发布会」（B 站）")
        self.assertEqual(texts[3], "视频「没了」（上传，文件已不在）")
        self.assertEqual(r["note"]["body"], it["body"])             # 正文原样
        self.assertNotIn("/api/jot/media", json.dumps(r["note"]["media"]))
        # 交给 Agent 的说明里讲了媒体行要原样保留
        hk = notes_pack.handoff_hook(self.aid, [{"type": "note", "id": it["id"], "name": "x"}])
        self.assertIn("::audio", hk["extra"])


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "需要 playwright 和 chromium")
class MediaBrowserTest(MediaBase):
    """插入弹窗（桌面下拉 / 手机底部弹层）→ 代码块、链接嵌入、曲库歌、上传视频、拖放音频（失败后重试）→ 预览 → 公开页。
    截图存 /tmp/notes-media-*.png（MEDIA_SHOTS_DIR 可改目录）。"""

    def _files(self, d):
        import shutil
        import subprocess
        mp4, mp3 = os.path.join(d, "clip.mp4"), os.path.join(d, "voice.mp3")
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=10", "-t", "1",
                            "-pix_fmt", "yuv420p", mp4], check=False, timeout=60)
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", mp3],
                           check=False, timeout=60)
        for p, data in ((mp4, MP4), (mp3, MP3)):
            if not os.path.exists(p) or not os.path.getsize(p):
                with open(p, "wb") as f:
                    f.write(data)
        return mp4, mp3

    def test_insert_desktop_and_mobile(self):
        self.nav_on()
        shots = os.environ.get("MEDIA_SHOTS_DIR", "/tmp")
        tmp = _tempfile.mkdtemp(prefix="nb-media-")
        self.addCleanup(_shutil.rmtree, tmp, True)
        mp4, mp3 = self._files(tmp)
        with open(mp3, "rb") as f:
            mp3_bytes = list(f.read())
        over = "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        # 测试环境不联网：外站嵌入（B 站播放器等）一律给一张假页面，不然 iframe 一直连不上会卡住输入
        ext_re = re.compile(r"^https?://(?!127\.0\.0\.1)")

        def fake_ext(route):
            route.fulfill(status=200, content_type="text/html; charset=utf-8",
                          body="<html><body style='margin:0;display:flex;align-items:center;justify-content:center;height:100vh;"
                               "background:#111;color:#eee;font:16px sans-serif'>外站播放器（测试替身）</body></html>")
        with patch("wbcore.handler.navidrome_json", side_effect=lambda ep, params=None, timeout=18: (
                {"searchResult3": {"song": [dict(SONG)]}}, None)):
            with sync_playwright() as pw:
                br = pw.chromium.launch(executable_path="/usr/bin/chromium", args=["--no-sandbox"])
                for tag, vw, vh, mobile in (("desktop", 1280, 860, False), ("mobile", 390, 844, True)):
                    it = self.save(title="插入测试 " + tag, body="开头一段。")
                    ctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                    ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                    ctx.route(ext_re, fake_ext)
                    pg = ctx.new_page()
                    errs = []
                    pg.on("pageerror", lambda e: errs.append(str(e)))
                    pg.goto("http://127.0.0.1:%d/?mode=notes&_wb_player_frame=1&id=%s" % (self.port, it["id"]))
                    pg.wait_for_selector("#nbEdMask.open #nbEdSt.ok")
                    pg.evaluate("() => { var b = document.getElementById('nbEdBody'); b.focus(); b.selectionStart = b.selectionEnd = b.value.length; }")

                    def open_item(name):
                        pg.wait_for_function("!document.getElementById('nbInMask').classList.contains('open')")
                        pg.wait_for_timeout(350)       # 等关闭动画走完
                        pg.click("#nbInsBtn")
                        if mobile:
                            pg.wait_for_selector("#nbInMask.open .nb-in-list [data-ins=%s]" % name)
                            pg.wait_for_timeout(450)
                            if name == "code":
                                pg.screenshot(path=os.path.join(shots, "notes-media-%s-menu.png" % tag))
                                self.assertLessEqual(pg.evaluate(over), 0)
                            pg.click("#nbInBody [data-ins=%s]" % name)
                        else:
                            pg.wait_for_selector("#nbInsMenu:not([hidden]) [data-ins=%s]" % name)
                            if name == "code":
                                pg.screenshot(path=os.path.join(shots, "notes-media-%s-menu.png" % tag))
                            pg.click("#nbInsMenu [data-ins=%s]" % name)
                        pg.wait_for_selector("#nbInMask.open.nb-mask, #nbInMask.open")
                        pg.wait_for_selector("#nbInMask .nb-in-%s" % name)

                    # 代码块
                    open_item("code")
                    pg.select_option("#nbInLang", "js")
                    pg.fill("#nbInCode", "const tpl = `<b>${name}</b>`; // 注释\nif (x > 1) { return \"</script>\"; }\n" + "let long = '" + "x" * 160 + "';")
                    pg.wait_for_timeout(700)
                    pg.screenshot(path=os.path.join(shots, "notes-media-%s-code.png" % tag))
                    self.assertLessEqual(pg.evaluate(over), 0)
                    pg.click("#nbInCodeGo")
                    pg.wait_for_function("!document.getElementById('nbInMask').classList.contains('open')")
                    self.assertIn("```js\nconst tpl", pg.input_value("#nbEdBody"))
                    # 链接嵌入
                    open_item("embed")
                    pg.fill("#nbInUrl", "https://www.bilibili.com/video/BV1xx411c7mD?p=2&spm_id_from=333&vd_source=abc")
                    pg.fill("#nbInEmT", "发布会 [回放]")
                    pg.wait_for_selector("#nbInEm .nb-in-ok")
                    pg.wait_for_timeout(300)
                    pg.screenshot(path=os.path.join(shots, "notes-media-%s-embed.png" % tag))
                    pg.click("#nbInEmGo")
                    pg.wait_for_function("document.getElementById('nbEdBody').value.indexOf('::embed[发布会 回放](https://www.bilibili.com/video/BV1xx411c7mD?p=2)') >= 0")
                    # 曲库里的歌
                    open_item("music")
                    pg.wait_for_selector("#nbInSgList .nb-sg")
                    pg.click("#nbInSgList .nb-sg >> nth=0")
                    pg.wait_for_function("document.getElementById('nbEdBody').value.indexOf('::audio[晴天 - 某歌手](song:s1)') >= 0")
                    # 上传视频（选择文件）
                    open_item("video")
                    with pg.expect_file_chooser() as fc:
                        pg.click("#nbInBody .nb-drop")
                    fc.value.set_files(mp4)
                    pg.wait_for_function("document.getElementById('nbEdBody').value.indexOf('::video[clip](/api/jot/media?id=') >= 0", timeout=15000)
                    # 拖放音频到正文：第一次上传失败 → 「重试」续传
                    fails = {"n": 0}

                    def flaky(route):
                        if fails["n"] == 0:
                            fails["n"] += 1
                            route.abort()
                        else:
                            route.continue_()
                    pg.route("**/api/jot/media/chunk*", flaky)
                    pg.evaluate("""(bytes) => {
                        var dt = new DataTransfer();
                        dt.items.add(new File([new Uint8Array(bytes)], 'voice.mp3', {type: 'audio/mpeg'}));
                        var b = document.getElementById('nbEdBody');
                        b.dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true}));
                    }""", mp3_bytes)
                    pg.wait_for_selector("#nbUpQ .nb-up.err [data-upa=retry]")
                    pg.wait_for_timeout(500)
                    pg.screenshot(path=os.path.join(shots, "notes-media-%s-retry.png" % tag))
                    self.assertLessEqual(pg.evaluate(over), 0)
                    pg.click("#nbUpQ [data-upa=retry]")
                    pg.wait_for_function("document.getElementById('nbEdBody').value.indexOf('::audio[voice](/api/jot/media?id=') >= 0", timeout=15000)
                    pg.unroute("**/api/jot/media/chunk*")
                    pg.wait_for_function("document.getElementById('nbEdSt').textContent.indexOf('已保存')===0", timeout=10000)
                    # 预览：音频（上传 + 曲库）、视频、嵌入、代码块（高亮 + 复制）
                    if mobile:
                        pg.click(".nb-mtabs a[data-pane=pv]")
                    pg.wait_for_selector("#nbEdPv .md-video video")
                    pg.wait_for_selector("#nbEdPv .md-embed iframe")
                    pg.wait_for_selector("#nbEdPv .md-code .md-copy")
                    self.assertEqual(pg.locator("#nbEdPv .md-audio audio").count(), 2)
                    self.assertGreater(pg.locator("#nbEdPv .md-code .tk-k").count(), 0)
                    self.assertEqual(pg.get_attribute("#nbEdPv video", "preload"), "metadata")
                    self.assertIsNotNone(pg.get_attribute("#nbEdPv video", "playsinline"))
                    self.assertEqual(pg.get_attribute("#nbEdPv .md-embed iframe", "src"),
                                     "https://player.bilibili.com/player.html?bvid=BV1xx411c7mD&page=2&autoplay=0")
                    pre_over = pg.evaluate("(() => { var p = document.querySelector('#nbEdPv .md-code pre'); return [p.scrollWidth > p.clientWidth, getComputedStyle(p).overflowX]; })()")
                    self.assertEqual(pre_over, [True, "auto"])     # 长行在代码块里横向滚动，不撑破页面
                    pg.eval_on_selector("#nbEdPv .md-code", "e => e.scrollIntoView()")
                    pg.wait_for_timeout(300)
                    pg.screenshot(path=os.path.join(shots, "notes-media-%s-preview.png" % tag))
                    self.assertLessEqual(pg.evaluate(over), 0, "横向溢出 %s" % tag)
                    if not mobile:
                        pg.eval_on_selector("#nbEdPv", "e => e.scrollTop = 0")
                    # 分享 → 公开页
                    pg.click("#nbEdShare")
                    pg.wait_for_selector("#nbShMask.open #nbShOn")
                    pg.click("#nbShOn")
                    pg.wait_for_selector("#nbShUrl")
                    url = pg.input_value("#nbShUrl")
                    pctx = br.new_context(viewport={"width": vw, "height": vh}, is_mobile=mobile, has_touch=mobile)
                    pctx.route(ext_re, fake_ext)
                    pp = pctx.new_page()
                    perrs = []
                    pp.on("pageerror", lambda e: perrs.append(str(e)))
                    pp.goto(url, wait_until="domcontentloaded")
                    pp.wait_for_selector(".md-code .md-copy")
                    self.assertEqual(pp.locator(".md-audio audio").count(), 2)
                    self.assertEqual(pp.locator(".md-video video").count(), 1)
                    self.assertEqual(pp.locator(".md-embed iframe").count(), 1)
                    self.assertGreater(pp.locator(".md-code .tk-s").count(), 0)
                    self.assertTrue(all("/n/" in s for s in pp.eval_on_selector_all("audio, video", "es => es.map(e => e.getAttribute('src'))")))
                    pp.wait_for_timeout(500)
                    self.assertEqual(pp.evaluate(over), 0, "公开页横向溢出 %s" % tag)
                    pp.screenshot(path=os.path.join(shots, "notes-media-%s-public.png" % tag), full_page=True)
                    pp.click(".md-copy")
                    self.assertEqual(perrs, [])
                    pctx.close()
                    pg.click("#nbShMask [data-close]")
                    pg.click("#nbEdDone")
                    pg.wait_for_function("!document.getElementById('nbEdMask').classList.contains('open')")
                    self.assertEqual(errs, [])
                    ctx.close()
                br.close()


if __name__ == "__main__":
    unittest.main()
