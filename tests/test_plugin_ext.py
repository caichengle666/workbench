"""插件扩展能力回归测试：配置型数据源（pluginsrc）、首页卡片（cards）、页面插件（pluginui：同源页面 + 草稿沙箱预览）。

用法：python3 tests/test_plugin_ext.py   （只用标准库；插件目录和数据都在临时目录里，数据源用本机临时 HTTP 服务）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好，测试不往仓库根目录写 auth.json、chat/ 等（L6）
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app
from wbcore.plugins import host as ph
from wbcore.plugins import drafts as pd
from wbcore.plugins import source as ps
from wbcore.plugins import page as pui

RSS = """<?xml version="1.0"?><rss><channel><item><title>指数 A 涨了</title><link>https://ex.com/1</link>
<pubDate>Wed, 25 Nov 2026 08:00:00 GMT</pubDate><description>&lt;b&gt;粗体&lt;/b&gt; 正文</description></item>
<item><title>指数 B 跌了</title><link>https://ex.com/2</link></item></channel></rss>"""
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>A</title><link href="https://ex.com/a"/><updated>2026-11-25</updated></entry></feed>"""


class Src(BaseHTTPRequestHandler):
    hits = 0
    mode = "ok"

    def log_message(self, *a):
        pass

    def do_GET(self):
        Src.hits += 1
        if Src.mode == "down":
            self.send_response(500); self.end_headers(); return
        if self.path.startswith("/rss"):
            body, ct = RSS, "application/rss+xml"
        elif self.path.startswith("/atom"):
            body, ct = ATOM, "application/atom+xml"
        elif self.path.startswith("/evil"):
            body, ct = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel><item><title>&a;</title></item></channel></rss>', "text/xml"
        elif self.path.startswith("/csv"):
            body, ct = "\ufeff品名,价格\n样品-A,7350\n样品-B,8100\n", "text/csv; charset=utf-8"
        else:
            body = json.dumps({"data": {"items": [{"name": "样品 A", "price": {"now": 7350}, "x": 1},
                                                  {"name": "样品 B", "price": {"now": 8100}, "x": 2}]}, "q": self.path})
            ct = "application/json"
        b = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


def plugin(root, pid, manifest, files=None):
    d = os.path.join(root, pid)
    os.makedirs(d, exist_ok=True)
    m = {"id": pid, "name": pid, "desc": "测试", "version": "1.0.0", "api_version": 2}
    m.update(manifest)
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False)
    for rel, text in (files or {}).items():
        fp = os.path.join(d, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(text)


class ExtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-ext-test-")
        cls._old_base = ph.BASE
        ph.BASE = cls.temp.name
        cls._old_block = ph._blocked_host
        ph._blocked_host = lambda host: ""          # 允许访问本机临时数据源
        cls._old_chat = (pd.chat_append, pd.chat_conv_ok, pd.chat_card_done)
        pd.chat_append = lambda *a, **k: 1
        pd.chat_card_done = lambda *a, **k: None
        pd.chat_conv_ok = lambda c: True
        ph._REG.clear()
        ph._scanned = False
        ph._started = False
        app.AUTH["is_default"] = False
        cls.token = "ext-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.src = ThreadingHTTPServer(("127.0.0.1", 0), Src)
        threading.Thread(target=cls.src.serve_forever, daemon=True).start()
        cls.surl = "http://127.0.0.1:%d" % cls.src.server_port
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_port
        cls.aid, cls.atok = next(iter(app.agent_tokens().items()))

    @classmethod
    def tearDownClass(cls):
        for s in (cls.server, cls.src):
            s.shutdown()
            s.server_close()
        app._SESSIONS.pop(cls.token, None)
        ph.BASE = cls._old_base
        ph._blocked_host = cls._old_block
        pd.chat_append, pd.chat_conv_ok, pd.chat_card_done = cls._old_chat
        ph._REG.clear()
        ph._scanned = False
        cls.temp.cleanup()

    def req(self, method, path, payload=None, auth=True, agent=False):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=40)
        h = {"Content-Type": "application/json"}
        if agent:
            h["Authorization"] = "Bearer " + self.atok
        elif auth:
            h.update({"Cookie": "wb_sess=" + self.token, "X-WB": "1"})
        c.request(method, path, body=json.dumps(payload).encode() if payload is not None else None, headers=h)
        r = c.getresponse()
        raw = r.read()
        hdr = dict(r.getheaders())
        c.close()
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = raw
        return r.status, body, hdr

    def enable(self, pid):
        s, d, _ = self.req("POST", "/api/plugin-admin/enable", {"id": pid})
        self.assertTrue(d["ok"], d)

    # ---------------- 校验 ----------------
    def test_a_validate_cards_and_source(self):
        v = lambda m: ph.validate_manifest(dict({"id": "x_y", "name": "n", "desc": "d", "version": "1", "api_version": 2}, **m), "x_y")
        caps = [{"name": "x_y.list", "mode": "read", "desc": "看"}, {"name": "x_y.add", "mode": "write", "desc": "加"}]
        self.assertEqual(v({"provides": caps, "cards": [{"title": "看", "capability": "x_y.list"}]}), [])
        self.assertTrue(any("mode=read" in e for e in v({"provides": caps, "cards": [{"title": "改", "capability": "x_y.add"}]})))
        self.assertTrue(any("旧写法" in e for e in v({"provides": caps, "cards": [{"title": "看", "action": "list"}]})))
        self.assertTrue(v({"provides": caps, "cards": [{"title": "看", "capability": "x_y.list"}] * 5}))
        self.assertTrue(any("type" in e for e in v({"provides": caps, "cards": [{"title": "看", "capability": "x_y.list", "type": "chart"}]})))
        self.assertTrue(any("every" in e for e in v({"provides": caps, "cards": [{"title": "看", "capability": "x_y.list", "every": 5}]})))
        self.assertTrue(any("every" in e for e in v({"provides": caps, "cards": [{"title": "看", "capability": "x_y.list", "every": True}]})))
        self.assertTrue(v({"cards": "x"}))
        good = {"type": "json", "url": "https://ex.com/a"}
        self.assertEqual(v({"source": good, "cards": [{"title": "源", "capability": "x_y.source"}]}), [])
        self.assertTrue(v({"source": dict(good, type="xml")}))
        self.assertTrue(v({"source": dict(good, url="ftp://x")}))
        self.assertTrue(v({"source": dict(good, max=0)}))
        self.assertTrue(v({"source": dict(good, fields=["a"])}))
        self.assertTrue(v({"source": good, "provides": [{"name": "x_y.source", "mode": "read", "desc": "x"}]}), "source 是保留能力名")

    # ---------------- 数据源 ----------------
    def test_b_json_source_cache_fields_stale(self):
        plugin(ph._plugins_dir(), "feed", {"source": {"type": "json", "url": self.surl + "/j?k={token}", "path": "data.items",
                                                       "fields": {"品名": "name", "现价": "price.now"}, "every": 600},
                                            "settings": [{"name": "token", "label": "令牌", "type": "secret"}],
                                            "cards": [{"title": "行情", "capability": "feed.source", "type": "table"}]})
        self.enable("feed")
        s, d, _ = self.req("POST", "/api/plugins/feed/source", {"args": {}})
        self.assertEqual(s, 502)
        self.assertIn("token", d["msg"], "缺设置项时说清楚要填什么")
        ph.settings_save("feed", {"token": "a b&c"})
        Src.hits = 0
        s, d, _ = self.req("POST", "/api/plugins/feed/source", {"args": {}})
        self.assertEqual(s, 200, d)
        self.assertEqual(d["items"], [{"品名": "样品 A", "现价": 7350}, {"品名": "样品 B", "现价": 8100}])
        self.req("POST", "/api/plugins/feed/source", {"args": {}})
        self.assertEqual(Src.hits, 1, "every 内用缓存")
        # 源挂了：返回上次数据并标 stale；失败后退避，不反复打对方
        cache = ph._read_json(ph._pdata("feed", "source.json"), {})
        cache["ok_at"] -= 3600
        ph._write_json(ph._pdata("feed", "source.json"), cache)
        Src.mode = "down"
        try:
            s, d, _ = self.req("POST", "/api/plugins/feed/source", {"args": {}})
            self.assertEqual((s, d.get("stale")), (200, True))
            self.assertEqual(len(d["items"]), 2)
            n = Src.hits
            self.req("POST", "/api/plugins/feed/source", {"args": {"force": True}})
            self.assertEqual(Src.hits, n, "失败 60 秒内不再请求")
        finally:
            Src.mode = "ok"
        # Agent 也能当工具用（只读）
        s, d, _ = self.req("GET", "/api/agent/plugins/tools", agent=True)
        t = [x for x in d["tools"] if x["plugin"] == "feed"]
        self.assertEqual([(x["capability"], x["allowed"]) for x in t], [("feed.source", True)])

    def test_c_rss_atom_csv_and_xml_entities(self):
        self.assertEqual([r["标题"] for r in ps.parse_rss(RSS)], ["指数 A 涨了", "指数 B 跌了"])
        self.assertEqual(ps.parse_rss(RSS)[0]["摘要"], "粗体 正文")
        self.assertEqual(ps.parse_rss(ATOM), [{"标题": "A", "链接": "https://ex.com/a", "时间": "2026-11-25"}])
        with self.assertRaises(ValueError):
            ps.parse_rss('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "a">]><rss/>')
        self.assertEqual(ps.parse({"type": "csv", "max": 1}, "\ufeff品名,价格\n样品 A,1\n样品 B,2\n"), [{"品名": "样品 A", "价格": "1"}])
        self.assertEqual(ps.parse({"type": "json", "path": "a.1.b"}, '{"a":[{"b":1},{"b":2}]}'), 2)
        self.assertIsNone(ps.parse({"type": "json", "path": "a.9"}, '{"a":[]}'))
        plugin(ph._plugins_dir(), "news2", {"source": {"type": "rss", "url": self.surl + "/evil"}})
        self.enable("news2")
        s, d, _ = self.req("POST", "/api/plugins/news2/source", {"args": {}})
        self.assertEqual(s, 502)
        self.assertIn("DOCTYPE", d["msg"])

    # ---------------- 首页卡片 ----------------
    def test_d_home_cards_only_for_enabled(self):
        plugin(ph._plugins_dir(), "kpi_box", {"provides": [{"name": "kpi_box.num", "desc": "数", "mode": "read"}],
                                              "cards": [{"title": "今日<数>", "capability": "kpi_box.num", "type": "metric", "every": 60,
                                                         "size": "full"}]},
               {"plugin.py": "def handle(ctx, name, args):\n    return {'ok': True, 'value': 42, 'unit': '单'}\n"})
        ph.scan()
        s, html, _ = self.req("GET", "/")
        html = html.decode("utf-8") if isinstance(html, bytes) else str(html)
        self.assertNotIn("今日&lt;数&gt;", html, "没启用不上首页")
        self.enable("kpi_box")
        s, html, _ = self.req("GET", "/?_wb_player_frame=1")
        html = html.decode("utf-8")
        self.assertIn("今日&lt;数&gt;", html, "标题要转义")
        import html as _h, re as _re
        metas = [json.loads(_h.unescape(x)) for x in _re.findall(r'data-plh="([^"]*)"', html)]
        self.assertIn({"p": "kpi_box", "a": "num", "t": "metric", "e": 60, "q": {}}, metas, "属性里的 JSON 要能原样取回")
        self.assertIn('class="widget wb-glass s12 pl-home"', html)
        s, d, _ = self.req("POST", "/api/plugins/kpi_box/num", {"args": {}})
        self.assertEqual(d["value"], 42)
        cards = ph.home_cards()
        self.assertIn("kpi_box", [c["plugin"] for c in cards])

    # ---------------- 页面插件 ----------------
    def test_e_page_plugin_same_origin_and_draft_sandbox(self):
        page = {"page/index.html": "<!doctype html><script src='/plugin-sdk.js'></script><p>hi</p>",
                "page/app.js": "1", "page/x.exe": "no"}
        plugin(ph._plugins_dir(), "board", {"name": 'x" onload="alert(1)', "provides": [{"name": "board.ping", "desc": "p", "mode": "read"}]},
               dict(page, **{"plugin.py": "def handle(ctx, name, args):\n    return {'ok': True, 'pong': 1}\n"}))
        ph.scan()
        self.assertEqual(self.req("GET", "/plugin-ui/board/index.html")[0], 404, "没启用不给")
        self.enable("board")
        s, body, h = self.req("GET", "/plugin-ui/board/index.html")
        self.assertEqual((s, h.get("Content-Type")), (200, "text/html; charset=utf-8"))
        self.assertEqual(self.req("GET", "/plugin-ui/board/app.js")[2].get("Content-Type"), "text/javascript; charset=utf-8")
        for bad in ("/plugin-ui/board/x.exe", "/plugin-ui/board/../manifest.json", "/plugin-ui/board/%2e%2e/plugin.py",
                    "/plugin-ui/board/nope.html", "/plugin-ui/Board/index.html", "/plugin-ui/board/plugin.py"):
            self.assertEqual(self.req("GET", bad)[0], 404, bad)
        s, _, _ = self.req("GET", "/plugin-ui/board/index.html", auth=False)
        self.assertIn(s, (200, 401), "没登录看到的是登录页")
        s, body, _ = self.req("GET", "/plugin-ui/board/index.html", auth=False)
        self.assertNotIn(b"<p>hi</p>", body if isinstance(body, bytes) else b"")
        s, sdk, h = self.req("GET", "/plugin-sdk.js", auth=False)
        self.assertEqual(s, 200)
        self.assertIn(b"WB=", sdk)
        s, html, _ = self.req("GET", "/?mode=plugins&view=board&_wb_player_frame=1")
        self.assertIn('src="/plugin-ui/board/index.html"', html.decode("utf-8"))
        self.assertIn('title="x&quot; onload=&quot;alert(1)"', html.decode("utf-8"), "插件名进属性要转义引号")
        rows = self.req("GET", "/api/plugin-admin/list")[1]["plugins"]
        self.assertTrue(next(p for p in rows if p["id"] == "board")["page"])

        # 草稿：令牌访问（不带 cookie），CSP sandbox；WB.call 走 draft-exec
        s, d, _ = self.req("POST", "/api/agent/plugin/propose", {"plugin": "dash", "title": "看板", "desc": "带页面"}, agent=True)
        tid = d["task"]["id"]
        self.req("POST", "/api/plugin-admin/draft", {"op": "approve", "task": tid})
        man = {"id": "dash", "name": "看板", "desc": "d", "version": "0.1.0", "api_version": 2,
               "provides": [{"name": "dash.ping", "desc": "p", "mode": "read"}, {"name": "dash.poke", "desc": "改", "mode": "write"}]}
        for rel, text in (("manifest.json", json.dumps(man, ensure_ascii=False)), ("page/index.html", "<p>draft</p>"),
                          ("plugin.py", "def handle(ctx, name, args):\n    return {'ok': True, 'pong': 2}\n")):
            s, d, _ = self.req("POST", "/api/agent/fs/write", {"path": "plugins_draft/dash/" + rel, "content": text}, agent=True)
            self.assertEqual(s, 200, d)
        t = next(x for x in self.req("GET", "/api/plugin-admin/list")[1]["drafts"] if x["plugin"] == "dash")
        self.assertTrue(t["page"])
        s, body, h = self.req("GET", t["preview"], auth=False)
        self.assertEqual((s, body), (200, b"<p>draft</p>"))
        self.assertIn("sandbox", h.get("Content-Security-Policy", ""))
        self.assertIn("connect-src 'none'", h["Content-Security-Policy"])
        bad = t["preview"].replace("/plugin-draft-ui/" + tid + ".", "/plugin-draft-ui/" + tid + ".0")
        self.assertEqual(self.req("GET", bad, auth=False)[0], 404, "签名不对")
        other = t["preview"].replace("/dash/", "/board/")
        self.assertEqual(self.req("GET", other, auth=False)[0], 404, "令牌只对自己的插件有效")
        self.assertEqual(pui.draft_token_ok("nodot"), None)
        s, d, _ = self.req("POST", "/api/plugin-admin/draft-exec", {"task": tid, "capability": "ping", "args": {}, "preview": True})
        self.assertEqual((d["ok"], d["result"]["pong"]), (True, 2))
        # 预览沙箱不能写：页面预览转来的 WB.call 只许本插件草稿的 read 能力
        s, d, _ = self.req("POST", "/api/plugin-admin/draft-exec", {"task": tid, "capability": "dash.poke", "args": {}, "preview": True})
        self.assertEqual((s, d["ok"]), (403, False))
        self.assertEqual(self.req("POST", "/api/plugin-admin/draft-exec", {"task": tid, "capability": "ping"}, agent=True)[0], 401)
        self.req("POST", "/api/plugin-admin/draft", {"op": "cancel", "task": tid})
        self.assertEqual(self.req("GET", t["preview"], auth=False)[0], 404, "任务结束后预览失效")
        self.assertEqual(self.req("POST", "/api/plugin-admin/draft-exec", {"task": tid, "capability": "ping"})[0], 404)

    # ---------------- 删除 / 回收站 ----------------
    def test_f_uninstall_to_trash_and_restore(self):
        plugin(ph._plugins_dir(), "trashy", {"provides": [{"name": "trashy.put", "desc": "存", "mode": "write"}]},
               {"plugin.py": "def handle(ctx, name, args):\n    ctx.store.set('v', 1)\n    return {'ok': True}\n"})
        ph.scan()
        self.enable("trashy")
        self.req("POST", "/api/plugins/trashy/put", {"args": {}})
        grants = os.path.join(ph.BASE, "data", "cap_grants.json")   # 旧版留下的授权（2026-12-02 二期起只留底不再读）
        os.makedirs(os.path.dirname(grants), exist_ok=True)
        old = {"version": 1, "grants": {"agent:*": {"trashy.put": 1}, "plugin:trashy": {"todos.create": 1}}}
        with open(grants, "w", encoding="utf-8") as f:
            json.dump(old, f)
        data_dir = ph._pdata("trashy")
        self.assertTrue(os.path.isfile(os.path.join(data_dir, "store.json")))
        s, d, _ = self.req("POST", "/api/plugin-admin/uninstall", {"id": "trashy"})
        self.assertEqual((s, d["msg"]), (400, "先停用再删除"))
        # 随仓库发布的包（mindmap 等）也能删：见 test_packs.test_pack_can_be_removed_and_restored
        self.assertEqual(self.req("POST", "/api/plugin-admin/uninstall", {"id": "trashy"}, agent=True)[0], 401)
        self.assertEqual(self.req("POST", "/api/plugin-admin/uninstall", {"id": "../x"})[0], 400)
        self.req("POST", "/api/plugin-admin/disable", {"id": "trashy"})
        s, d, _ = self.req("POST", "/api/plugin-admin/uninstall", {"id": "trashy"})
        self.assertTrue(d["ok"], d)
        self.assertFalse(os.path.exists(os.path.join(ph._plugins_dir(), "trashy")))
        self.assertTrue(os.path.isfile(os.path.join(data_dir, "store.json")), "默认保留数据")
        self.assertNotIn("trashy", [p["id"] for p in d["plugins"]], "列表里不再显示")
        with open(grants, encoding="utf-8") as f:
            self.assertEqual(json.load(f), old, "旧授权数据不删不改（不再读来做判断）")
        os.remove(grants)
        t = [x for x in d["trash"] if x["id"] == "trashy"][0]
        self.assertFalse(t["with_data"])
        self.assertEqual(self.req("POST", "/api/plugins/trashy/put", {"args": {}})[0], 404)
        # 恢复：回来是停用状态，数据还在
        s, d, _ = self.req("POST", "/api/plugin-admin/restore", {"name": t["name"]})
        self.assertTrue(d["ok"], d)
        p = next(x for x in d["plugins"] if x["id"] == "trashy")
        self.assertEqual(p["status"], "off")
        self.assertNotIn(t["name"], [x["name"] for x in d["trash"]])
        self.assertEqual(self.req("POST", "/api/plugin-admin/restore", {"name": t["name"]})[0], 400, "不能恢复两次")
        self.assertEqual(self.req("POST", "/api/plugin-admin/restore", {"name": "../../x"})[0], 400)
        # 连数据一起删 → 恢复时数据也回来；已有同名插件时不覆盖
        s, d, _ = self.req("POST", "/api/plugin-admin/uninstall", {"id": "trashy", "with_data": True})
        self.assertTrue(d["ok"])
        self.assertFalse(os.path.exists(data_dir), "数据进了回收站")
        t = [x for x in d["trash"] if x["id"] == "trashy"][0]
        self.assertTrue(t["with_data"])
        plugin(ph._plugins_dir(), "trashy", {})
        s, d, _ = self.req("POST", "/api/plugin-admin/restore", {"name": t["name"]})
        self.assertEqual(s, 400, "已有同名插件不覆盖")
        import shutil as _sh
        _sh.rmtree(os.path.join(ph._plugins_dir(), "trashy"))
        s, d, _ = self.req("POST", "/api/plugin-admin/restore", {"name": t["name"]})
        self.assertTrue(d["ok"], d)
        self.assertTrue(os.path.isfile(os.path.join(data_dir, "store.json")), "数据跟着回来")
        # 有开发中草稿时不能删
        s, d, _ = self.req("POST", "/api/agent/plugin/propose", {"plugin": "trashy", "title": "升级", "desc": "x"}, agent=True)
        tid = d["task"]["id"]
        self.req("POST", "/api/plugin-admin/draft", {"op": "approve", "task": tid})
        s, d, _ = self.req("POST", "/api/plugin-admin/uninstall", {"id": "trashy"})
        self.assertEqual(s, 400)
        self.assertIn("草稿", d["msg"])
        self.req("POST", "/api/plugin-admin/draft", {"op": "cancel", "task": tid})
        self.assertTrue(self.req("POST", "/api/plugin-admin/uninstall", {"id": "trashy"})[1]["ok"])
        # 坏名字的插件文件夹也能删（scan 认、id 校验不过的那种）
        os.makedirs(os.path.join(ph._plugins_dir(), "Bad-Name"))
        ph.scan()
        s, d, _ = self.req("POST", "/api/plugin-admin/uninstall", {"id": "Bad-Name"})
        self.assertTrue(d["ok"], d)


    def test_g_purge_from_trash(self):
        plugin(ph._plugins_dir(), "gone", {})
        ph.scan()
        s, d, _ = self.req("POST", "/api/plugin-admin/uninstall", {"id": "gone", "with_data": True})
        self.assertTrue(d["ok"], d)
        t = [x for x in d["trash"] if x["id"] == "gone"][0]
        self.assertEqual(self.req("POST", "/api/plugin-admin/purge", {"name": t["name"]}, agent=True)[0], 401)
        self.assertEqual(self.req("POST", "/api/plugin-admin/purge", {"name": "../../x"})[0], 400)
        self.assertEqual(self.req("POST", "/api/plugin-admin/purge", {"name": "pack:../x"})[0], 400)
        s, d, _ = self.req("POST", "/api/plugin-admin/purge", {"name": t["name"]})
        self.assertTrue(d["ok"], d)
        self.assertNotIn(t["name"], [x["name"] for x in d["trash"]])
        self.assertFalse(os.path.exists(os.path.join(pd._trash_root(), t["name"])), "从磁盘删掉")
        self.assertEqual(self.req("POST", "/api/plugin-admin/purge", {"name": t["name"]})[0], 400)
        self.assertEqual(self.req("POST", "/api/plugin-admin/restore", {"name": t["name"]})[0], 400, "彻底删了不能恢复")

if __name__ == "__main__":
    unittest.main(verbosity=2)
