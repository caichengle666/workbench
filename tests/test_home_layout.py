"""首页布局（wbcore/homelayout.py，GET/POST /api/home/layout，2026-11-30）+ 三张新小卡（导图 / 快传 / 随手记）。

python3 -m unittest -v tests.test_home_layout
浏览器用例需要 Playwright + /usr/bin/chromium（没有就跳过），截图写 /tmp/home-layout-*.png（HOME_LAYOUT_SHOTS 可改目录）。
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
import re
import shutil
import stat
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-homelayout-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import homelayout, views_home  # noqa: E402
from wbcore import mindmap as mm_store  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.plugins import host as ph  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

SHOTS = os.environ.get("HOME_LAYOUT_SHOTS", "/tmp")
NEW_CARDS = ("pack:mindmap:recent", "pack:notes:recent", "pack:files:recent")
# 2026-12-02：内核卡「Agent 最近做了什么」（agent_actions）默认显示，排在顶部卡片区最后
GRID_DEFAULT = ["calendar", "countdown", "weather", "links", "status"] + list(NEW_CARDS) + ["agent_actions"]
OFF_PACKS = ()   # 开源版不带要连外网取数的行业包；首页下方大卡片的排法用单元测试


def _start():
    app.AUTH["is_default"] = False
    token = "homelayout-test-session"
    app._SESSIONS[token] = 4_000_000_000
    server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, token


def _reset():
    for p in ("mindmap", "files", "notes"):
        ext.set_enabled(p, True)
    for p in OFF_PACKS:
        ext.set_enabled(p, False)
    try:
        os.remove(homelayout.layout_file())
    except FileNotFoundError:
        pass


def _saved():
    with open(homelayout.layout_file(), encoding="utf-8") as f:
        return json.load(f)


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.token = _start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _reset()

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        h = {}
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        h.update(headers or {})
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            h["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        raw = r.read().decode("utf-8", "replace")
        conn.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, raw

    def home(self):
        st, body = self.req("GET", "/?mode=home&_wb_player_frame=1")
        self.assertEqual(st, 200)
        return body

    @staticmethod
    def grid_ids(body):
        g = body.split('id="homeGrid"', 1)[1].split('id="cdModal"', 1)[0]
        return re.findall(r'class="widget(?: wb-glass)? home-card[^"]*"[^>]*data-card="([^"]+)"', g)


class ApiTest(_Base):
    def test_auth_xwb_origin(self):
        self.assertEqual(self.req("GET", "/api/home/layout", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/home/layout", xwb=False)[0], 403)
        self.assertEqual(self.req("POST", "/api/home/layout", {"reset": True}, auth=False)[0], 401)
        self.assertEqual(self.req("POST", "/api/home/layout", {"reset": True}, xwb=False)[0], 403)
        st, _ = self.req("POST", "/api/home/layout", {"visible": {"weather": False}}, headers={"Origin": "https://evil.example"})
        self.assertEqual(st, 403)
        st, _ = self.req("POST", "/api/home/layout", {"visible": {"weather": False}}, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)
        self.assertFalse(os.path.exists(homelayout.layout_file()), "被拒的请求不能写盘")
        # 同源的 Origin 可以
        st, d = self.req("POST", "/api/home/layout", {"visible": {"weather": False}},
                         headers={"Origin": "http://127.0.0.1:%d" % self.server.server_port, "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(st, 200, d)

    def test_agent_token_cannot_write(self):
        """Agent 没有改首页布局的口子：Bearer 令牌不是登录会话；能力注册表里也没有 home.* 写能力。"""
        st, _ = self.req("POST", "/api/home/layout", {"reset": True}, auth=False, headers={"Authorization": "Bearer x"})
        self.assertEqual(st, 401)
        from wbcore.plugins import capabilities as caps
        self.assertFalse([c for c in caps.all_caps("home.") if c.get("mode") == "write"])

    def test_bad_json_and_shapes(self):
        st, d = self.req("POST", "/api/home/layout", b"{not json")
        self.assertEqual(st, 400)
        for body in ([1, 2], "x", {}, {"visible": []}, {"visible": {"weather": "no"}}, {"order": "calendar"},
                     {"order": ["calendar", "calendar"]}, {"order": [1]}, {"migrate": True, "order": "x"}):
            st, d = self.req("POST", "/api/home/layout", body)
            self.assertEqual(st, 400, (body, d))
        self.assertFalse(os.path.exists(homelayout.layout_file()))

    def test_size_limit(self):
        st, _ = self.req("POST", "/api/home/layout", b'{"order":[' + b'"x",' * 6000 + b'"y"]}')
        self.assertEqual(st, 413)

    def test_default_state(self):
        st, d = self.req("GET", "/api/home/layout")
        self.assertEqual(st, 200)
        self.assertFalse(d["saved"])
        ids = [c["id"] for c in d["cards"]]
        self.assertEqual(ids[:9], GRID_DEFAULT)
        self.assertEqual(ids[-2:], ["agents", "memo"])
        self.assertTrue(all(c["on"] and c["default_on"] for c in d["cards"]))
        self.assertEqual(self.grid_ids(self.home()), GRID_DEFAULT, "默认：现有卡片顺序不变，三张新卡在后面")

    def test_unknown_id_rejected(self):
        for body in ({"visible": {"pack:nope:x": False}}, {"order": ["calendar", "bogus"]}, {"visible": {"../x": True}}):
            st, d = self.req("POST", "/api/home/layout", body)
            self.assertEqual(st, 400, body)
            self.assertIn("没有这张卡片", d["msg"])

    def test_unknown_ids_in_file_kept_but_ignored(self):
        os.makedirs(os.path.dirname(homelayout.layout_file()), exist_ok=True)
        with open(homelayout.layout_file(), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "visible": {"pack:ghost:x": False, "weather": False},
                       "order": ["pack:ghost:x", "status", "calendar"]}, f)
        st, d = self.req("GET", "/api/home/layout")
        self.assertNotIn("pack:ghost:x", [c["id"] for c in d["cards"]])
        # 文件里只排了一部分：排过的几张占住它们默认的位置、按文件的先后填（日历原来第 1、状态原来第 5）
        self.assertEqual(self.grid_ids(self.home())[:4], ["status", "countdown", "links", "calendar"])
        st, d = self.req("POST", "/api/home/layout", {"visible": {"links": False}, "order": ["links", "calendar"]})
        self.assertEqual(st, 200, d)
        s = _saved()
        self.assertIs(s["visible"]["pack:ghost:x"], False)
        self.assertIn("pack:ghost:x", s["order"])
        st, d = self.req("POST", "/api/home/layout", {"reset": True})
        s = _saved()
        self.assertEqual(s["visible"], {"pack:ghost:x": False}, "恢复默认只清目录里的，不在目录里的留着")
        self.assertEqual(s["order"], ["pack:ghost:x"])
        self.assertTrue(all(c["on"] for c in d["cards"]))
        self.assertEqual(self.grid_ids(self.home()), GRID_DEFAULT)

    def test_toggle_order_and_render(self):
        st, d = self.req("POST", "/api/home/layout", {"visible": {"weather": False, "pack:files:recent": False}})
        self.assertEqual(st, 200)
        on = {c["id"]: c["on"] for c in d["cards"]}
        self.assertFalse(on["weather"])
        self.assertFalse(on["pack:files:recent"])
        body = self.home()
        self.assertNotIn('data-card="weather"', body)
        self.assertNotIn('data-lz="weather"', body)
        self.assertNotIn('data-card="pack:files:recent"', body)
        self.assertNotIn('data-lz="pack:files:recent"', body)
        # 隐藏的卡片懒加载接口也不给
        st, d = self.req("GET", "/api/home/cards?ids=weather,pack:files:recent,pack:notes:recent")
        self.assertEqual(sorted(d["cards"]), ["pack:notes:recent", "weather"])   # weather 是旧懒加载 id，接口照旧给
        st, d = self.req("POST", "/api/home/layout", {"order": ["pack:notes:recent", "status", "calendar"]})
        self.assertEqual(st, 200)
        self.assertEqual(self.grid_ids(self.home()),
                         ["pack:notes:recent", "status", "calendar", "countdown", "links", "pack:mindmap:recent", "agent_actions"])
        self.assertEqual(stat.S_IMODE(os.stat(homelayout.layout_file()).st_mode), 0o600)
        # 只改一个区域的顺序不影响别的区域
        st, d = self.req("POST", "/api/home/layout", {"order": ["memo", "agents"]})
        ids = [c["id"] for c in d["cards"]]
        self.assertLess(ids.index("memo"), ids.index("agents"))
        self.assertEqual(self.grid_ids(self.home())[0], "pack:notes:recent")
        body = self.home()
        self.assertLess(body.index('id="notesList"'), body.index('href="/?mode=agent&view=command"'))

    def test_need_one(self):
        cards = self.req("GET", "/api/home/layout")[1]["cards"]
        allbut = {c["id"]: False for c in cards[1:]}
        st, d = self.req("POST", "/api/home/layout", {"visible": allbut})
        self.assertEqual(st, 200)
        st, d = self.req("POST", "/api/home/layout", {"visible": {cards[0]["id"]: False}})
        self.assertEqual(st, 400)
        self.assertEqual(d.get("code"), "need_one")
        self.assertTrue(self.req("GET", "/api/home/layout")[1]["cards"][0]["on"])
        body = self.home()
        self.assertIn('id="hlEdit"', body, "全藏到只剩一张时「编辑首页」按钮还在")

    def test_concurrent_posts(self):
        ids = ["calendar", "countdown", "weather", "links", "status", "pack:mindmap:recent", "pack:notes:recent", "memo"]
        errs = []

        def one(i):
            try:
                st, d = self.req("POST", "/api/home/layout", {"visible": {i: False}})
                if st != 200:
                    errs.append((i, st, d))
            except Exception as e:
                errs.append((i, e))
        ths = [threading.Thread(target=one, args=(i,)) for i in ids for _ in range(2)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        self.assertEqual(errs, [])
        s = _saved()
        for i in ids:
            self.assertIs(s["visible"].get(i), False, i)
        leftovers = [n for n in os.listdir(os.path.dirname(homelayout.layout_file())) if n.startswith("home_layout.json.")]
        self.assertEqual(leftovers, [], "没有残留临时文件")

    def test_migrate_local_order(self):
        old = ["status", "links", "nope", "weather", "calendar", "countdown"]
        st, d = self.req("POST", "/api/home/layout", {"migrate": True, "order": old})
        self.assertEqual(st, 200)
        self.assertTrue(d["migrated"])
        self.assertTrue(d["saved"])
        self.assertEqual(_saved()["order"], ["status", "links", "weather", "calendar", "countdown"])
        self.assertEqual(self.grid_ids(self.home())[:5], ["status", "links", "weather", "calendar", "countdown"])
        # 再搬一次（另一台设备的本地排序）：服务器已有，不覆盖
        st, d = self.req("POST", "/api/home/layout", {"migrate": True, "order": ["calendar", "status"]})
        self.assertEqual(st, 200)
        self.assertFalse(d["migrated"])
        self.assertEqual(_saved()["order"][0], "status")

    def test_toggle_only_keeps_migration_open(self):
        """只改了开关、没排过序：别的设备的旧本地排序还能搬上来一次。"""
        self.req("POST", "/api/home/layout", {"visible": {"links": False}})
        self.assertIsNone(_saved()["order"])
        st, d = self.req("POST", "/api/home/layout", {"migrate": True, "order": ["status", "calendar"]})
        self.assertTrue(d["migrated"])

    def test_corrupt_file_means_default(self):
        os.makedirs(os.path.dirname(homelayout.layout_file()), exist_ok=True)
        with open(homelayout.layout_file(), "w") as f:
            f.write("{oops")
        self.assertEqual(self.grid_ids(self.home()), GRID_DEFAULT)
        st, d = self.req("GET", "/api/home/layout")
        self.assertEqual(st, 200)
        self.assertFalse(d["saved"])

    def test_pack_disabled_card_gone_setting_kept(self):
        self.req("POST", "/api/home/layout", {"visible": {"pack:mindmap:recent": False}})
        ext.set_enabled("mindmap", False)
        ext.set_enabled("notes", False)
        st, d = self.req("GET", "/api/home/layout")
        ids = [c["id"] for c in d["cards"]]
        self.assertNotIn("pack:mindmap:recent", ids)
        self.assertNotIn("pack:notes:recent", ids)
        self.assertIn("pack:files:recent", ids)
        body = self.home()
        self.assertNotIn('data-card="pack:notes:recent"', body)
        st, d = self.req("GET", "/api/home/cards?ids=pack:notes:recent")
        self.assertEqual(d["cards"], {})
        # 停用的包的卡片 id 现在不认，但文件里原来的设置留着
        self.assertEqual(self.req("POST", "/api/home/layout", {"visible": {"pack:notes:recent": False}})[0], 400)
        self.req("POST", "/api/home/layout", {"visible": {"links": False}})
        self.assertIs(_saved()["visible"]["pack:mindmap:recent"], False)
        ext.set_enabled("mindmap", True)
        st, d = self.req("GET", "/api/home/layout")
        self.assertFalse({c["id"]: c["on"] for c in d["cards"]}["pack:mindmap:recent"], "再启用后原来的设置还在")


class AssetTest(_Base):
    def test_static_assets_versioned(self):
        body = self.home()
        self.assertIn("/static/home-layout.js?v=" + views_home.HOME_LAYOUT_VER, body)
        self.assertIn("/static/home-layout.css?v=" + views_home.HOME_LAYOUT_VER, body)
        self.assertNotRegex(body, r'<script src="/static/home-layout[^"]*"></script>', "首页外链脚本都要 defer")
        for p, ct in (("/static/home-layout.js", "javascript"), ("/static/home-layout.css", "text/css")):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
            conn.request("GET", p + "?v=" + views_home.HOME_LAYOUT_VER)
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200, p)
            self.assertIn(ct, r.getheader("Content-Type"))
            self.assertIn("immutable", r.getheader("Cache-Control") or "")
        from packs.notes import views as nviews
        self.assertEqual(nviews.ASSET_VER, "20261204mc1", "notes.js 改了（实时更新），?v= 要跟着改")


class CardTest(_Base):
    def test_new_cards_data(self):
        mid, _ = mm_store.mindmap_create("季度规划 <b>")
        from packs.notes import core as ncore
        it = ncore.save({"cat": "idea", "title": "灵感一则", "body": "正文", "tags": [], "date": "2026-11-30"})
        ncore.save({"cat": "work", "title": "华东客户", "body": "拜访", "tags": [], "date": "2026-11-30",
                    "fields": {"category": "客户跟进"}})
        from packs.files import clip
        clip.add_text("报价 7820 <script>", "Windows")
        st, d = self.req("POST", "/api/files/upload/init", {"name": "报价单.txt", "size": 5})
        self.assertEqual(st, 200, d)
        st, d = self.req("POST", "/api/files/upload/chunk?uid=%s&offset=0" % d["uid"], b"hello")
        self.assertEqual(st, 200, d)
        fid = d["item"]["id"]
        st, d = self.req("GET", "/api/home/cards?ids=" + ",".join(NEW_CARDS))
        c = d["cards"]
        self.assertTrue(all(c[i]["ok"] for i in NEW_CARDS), c)
        mmh = c["pack:mindmap:recent"]["html"]
        self.assertIn('href="/?mode=mindmap&amp;map=%s"' % mid, mmh)
        self.assertIn("季度规划 &lt;b&gt;", mmh)
        fh = c["pack:files:recent"]["html"]
        self.assertIn('href="/?mode=files&amp;id=%s"' % fid, fh)
        self.assertIn("报价单.txt", fh)
        self.assertIn("报价 7820 &lt;script&gt;", fh)
        self.assertIn("剪贴板", fh)
        self.assertNotIn("<script>", fh)
        nh = c["pack:notes:recent"]["html"]
        self.assertIn('href="/?mode=notes&amp;id=%s"' % it["id"], nh)
        self.assertIn("灵感一则", nh)
        self.assertNotIn("华东客户", nh, "工作记录不进随手记小卡")
        self.assertIn('href="/?mode=notes&amp;view=new"', nh)

    def test_card_error_isolated(self):
        cat = homelayout.catalog()
        item = next(x for x in cat if x["id"] == "pack:mindmap:recent")["item"]
        old = item["data"]
        item["data"] = lambda: 1 / 0
        try:
            st, d = self.req("GET", "/api/home/cards?ids=pack:mindmap:recent,pack:notes:recent")
        finally:
            item["data"] = old
        self.assertFalse(d["cards"]["pack:mindmap:recent"]["ok"])
        self.assertTrue(d["cards"]["pack:notes:recent"]["ok"])
        item["data"] = lambda: {"ok": False, "msg": "数据源连不上"}
        try:
            st, d = self.req("GET", "/api/home/cards?ids=pack:mindmap:recent")
        finally:
            item["data"] = old
        self.assertEqual(d["cards"]["pack:mindmap:recent"], {"ok": False, "html": "", "msg": "数据源连不上"})

    def test_card_body_rules(self):
        h = views_home.card_body({"type": "list", "items": [
            {"title": "<x>" * 40, "url": "https://evil.example/", "sub": "s", "badge": "很长很长很长很长的标"},
            {"title": "ok", "url": "//evil.example/"}, {"title": "in", "url": "/?mode=notes"},
            {"title": "js", "url": "javascript:alert(1)"}, {"title": ""}, "bad"] + [{"title": str(i)} for i in range(9)],
            "actions": [{"text": "去", "url": "/?mode=files"}, {"text": "外", "url": "http://x"}, {"text": "三", "url": "/a"}],
            "note": "n"})
        self.assertNotIn("evil", h)
        self.assertNotIn("javascript", h)
        self.assertIn('href="/?mode=notes"', h)
        self.assertNotIn("<x>", h)
        self.assertEqual(h.count("<li>"), 4, "最多 6 条，空标题 / 非对象跳过")
        self.assertIn("很长很长很长很…", h)
        self.assertEqual(h.count('class="hc-act"'), 1)
        self.assertIn("暂无内容", views_home.card_body({"type": "list", "items": []}))
        self.assertIn("没有", views_home.card_body({"type": "metric", "empty": "没有"}))
        self.assertIn("12.5", views_home.card_body({"type": "metric", "value": 12.5, "unit": "吨", "url": "/x"}))
        self.assertIn("暂不可用：坏了", views_home.card_body({"ok": False, "msg": "坏了"}))
        with self.assertRaises(ValueError):
            views_home.card_body({"type": "chart"})

    def test_register_validation(self):
        r = ext.Registrar("zz_test")
        bad = [dict(slot="card", title="x", data=None), dict(slot="card", title="", data=dict),
               dict(slot="card", title="一二三四五六七八九十一二三", data=dict),
               dict(slot="card", title="x", data=dict, url="https://x"), dict(slot="card", title="x", data=dict, url="//x"),
               dict(slot="card", title="x", data=dict, every=5), dict(slot="card", key="Bad-Key", title="x", data=dict),
               dict(slot="kpi")]
        for kw in bad:
            with self.assertRaises(ValueError, msg=kw):
                r.home(**kw)
        with self.assertRaises(ValueError):
            ext.Registrar("mindmap").home("card", key="recent", title="重名", data=dict)

    def test_user_plugin_card_ids(self):
        self.assertTrue(ph.validate_cards([{"title": "t", "capability": "p.list", "id": "Bad id"}], {"p.list"}))
        self.assertEqual(ph.validate_cards([{"title": "t", "capability": "p.list", "id": "recent"}], {"p.list"}), [])

    def test_main_rows_packing(self):
        """下方大卡片：默认顺序和改动前一样两两成行；只剩一张占满；两张窄卡各半行。"""
        def eff(*ids):
            out = []
            for i in ids:
                c = {"id": i, "region": "main", "on": True}
                if i.startswith("m"):
                    c["slot"] = i.replace("m", "main")
                out.append(c)
            return out
        orig_slot, orig_ag, orig_nt = views_home.lazy_slot, views_home.card_agents, views_home.card_notes
        views_home.lazy_slot = lambda n, vis=None: '<div class="widget wb-glass s8 X%s">' % n
        views_home.card_agents = lambda: '<div class="widget wb-glass s4">AG</div>'
        views_home.card_notes = lambda: '<div class="widget wb-glass s4">NT</div>'
        try:
            self.assertEqual(views_home._main_rows(eff("m1", "agents", "m2", "memo"), {}),
                             '<div class="g12"><div class="widget wb-glass s8 Xmain1"><div class="widget wb-glass s4">AG</div></div>'
                             '<div class="g12"><div class="widget wb-glass s8 Xmain2"><div class="widget wb-glass s4">NT</div></div>')
            self.assertEqual(views_home._main_rows(eff("agents", "memo"), {}),
                             '<div class="g12"><div class="widget wb-glass hs">AG</div><div class="widget wb-glass hs">NT</div></div>')
            self.assertEqual(views_home._main_rows(eff("memo"), {}), '<div class="g12 hl-one"><div class="widget wb-glass s4">NT</div></div>')
            self.assertEqual(views_home._main_rows(eff("m1", "m2"), {}).count("hl-one"), 2)
        finally:
            views_home.lazy_slot, views_home.card_agents, views_home.card_notes = orig_slot, orig_ag, orig_nt


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BrowserTest(_Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
        _reset()
        if not [r for r in mm_store.mindmap_list(False) if r["title"] == "产品路线图"]:
            mm_store.mindmap_create("产品路线图")
            mm_store.mindmap_create("客户拜访计划")
            from packs.notes import core as ncore
            ncore.save({"cat": "idea", "title": "把报价单做成模板", "body": "想法", "tags": [], "date": "2026-11-30"})
            ncore.save({"cat": "diary", "title": "周一复盘", "body": "今天", "tags": [], "date": "2026-11-29"})
            from packs.files import clip
            clip.add_text("样品 A 今日报价 7820，明早发客户", "iPhone")

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()
        super().tearDownClass()

    def page(self, w, h, mobile=False, local_order=None):
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        init = "try{localStorage.setItem('wbp_theme','light');localStorage.removeItem('wbp_more_closed');"
        if local_order:
            init += "localStorage.setItem('wbp_home_order_v1',%s);" % json.dumps(json.dumps(local_order))
        ctx.add_init_script(init + "}catch(e){}")
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:%d/?mode=home" % self.server.server_port, wait_until="load")
        pg.wait_for_selector("#wbPlayerFrame")
        fr = None
        for _ in range(100):
            fr = next((f for f in pg.frames if f != pg.main_frame and "mode=home" in f.url), None)
            if fr:
                break
            pg.wait_for_timeout(100)
        fr.wait_for_selector("#hlEdit")
        self.addCleanup(ctx.close)
        self.errs = errs
        return pg, fr

    def grid(self, fr):
        return fr.evaluate("() => Array.prototype.map.call(document.querySelectorAll('#homeGrid .home-card'),"
                           " function(c){return c.getAttribute('data-card')})")

    def no_hscroll(self, fr):
        return fr.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1")

    def wait_cards(self, fr):
        """懒加载：进视口（提前 300px）才取；手机上一张张滚过去。"""
        for _ in range(40):
            left = fr.evaluate("() => { var e=document.querySelector('#homeGrid [data-lz]'); if(!e) return 0;"
                               " e.scrollIntoView({block:'center'}); return 1; }")
            if not left:
                break
            fr.wait_for_timeout(250)
        fr.wait_for_function("() => document.querySelectorAll('#homeGrid [data-lz]').length === 0", timeout=15000)
        fr.evaluate("() => window.scrollTo(0,0)")

    def open_dialog(self, fr):
        fr.click("#hlEdit")
        fr.wait_for_selector("#hlModal.open .hl-row")
        fr.wait_for_timeout(450)   # 3D 弹出动画

    def row_btn(self, fr, cid, sel):
        return fr.locator('.hl-row[data-id="%s"] %s' % (cid, sel))

    def close_and_reload(self, fr, pg):
        with pg.expect_event("framenavigated", timeout=10000):
            fr.click("#hlDone")
        for _ in range(100):
            f2 = next((f for f in pg.frames if f != pg.main_frame and "mode=home" in f.url), None)
            try:
                if f2 and f2.query_selector("#hlEdit"):
                    return f2
            except Exception:
                pass
            pg.wait_for_timeout(100)
        self.fail("首页没重新载入")

    def _flow(self, w, h, mobile, tag):
        pg, fr = self.page(w, h, mobile)
        self.assertEqual(self.grid(fr), GRID_DEFAULT)
        self.wait_cards(fr)
        for cid, text in (("pack:mindmap:recent", "产品路线图"), ("pack:notes:recent", "把报价单做成模板"),
                          ("pack:files:recent", "样品 A")):
            self.assertIn(text, fr.inner_text('[data-card="%s"]' % cid))
        self.assertTrue(self.no_hscroll(fr), "首页不横向溢出")
        for cid in NEW_CARDS:   # 小卡不超出卡片
            ov = fr.evaluate("(s) => { var c=document.querySelector(s); var r=c.getBoundingClientRect();"
                             " return Array.prototype.some.call(c.querySelectorAll('*'), function(e){var x=e.getBoundingClientRect();"
                             " return x.width && (x.right > r.right + 1 || x.left < r.left - 1);}); }", '[data-card="%s"]' % cid)
            self.assertFalse(ov, cid)
        fr.evaluate("() => document.querySelector('[data-card=\"pack:mindmap:recent\"]').scrollIntoView({block:'center'})")
        pg.wait_for_timeout(300)
        pg.screenshot(path=os.path.join(SHOTS, "home-layout-%s-cards.png" % tag))
        fr.evaluate("() => window.scrollTo(0,0)")
        # 点开弹窗：关一张、调顺序
        self.open_dialog(fr)
        box = fr.evaluate("() => { var r=document.querySelector('#hlModal .hl-box').getBoundingClientRect();"
                          " return [r.left, r.right, r.top, r.bottom, window.innerWidth, window.innerHeight]; }")
        self.assertGreaterEqual(box[0], -0.5)
        self.assertLessEqual(box[1], box[4] + 0.5, "弹窗不超出屏幕宽")
        self.assertLessEqual(box[3], box[5] + 0.5, "弹窗不超出屏幕高")
        self.assertEqual(fr.locator(".hl-row").count(), 11)   # 9 张顶部（含 Agent 最近做了什么）+ Agent + 便签（行业包关着）
        self.row_btn(fr, "weather", ".hl-sw").click()
        fr.wait_for_selector('.hl-row[data-id="weather"] .hl-sw[aria-checked="false"]')
        self.row_btn(fr, "pack:files:recent", '[data-mv="-1"]').click()
        fr.wait_for_function("() => { var r=document.querySelectorAll('.hl-grp')[0].querySelectorAll('.hl-row');"
                             " return r[6] && r[6].getAttribute('data-id') === 'pack:files:recent'; }")
        self.assertTrue(self.row_btn(fr, "calendar", '[data-mv="-1"]').is_disabled())
        pg.screenshot(path=os.path.join(SHOTS, "home-layout-%s-dialog.png" % tag))
        fr = self.close_and_reload(fr, pg)
        self.assertEqual(self.grid(fr), ["calendar", "countdown", "links", "status", "pack:mindmap:recent",
                                         "pack:files:recent", "pack:notes:recent", "agent_actions"])
        self.assertEqual(fr.locator('[data-card="weather"]').count(), 0)
        self.assertTrue(self.no_hscroll(fr))
        # 全关到只剩一张：最后一张关不掉，有提示
        self.open_dialog(fr)
        st, d = self.req("GET", "/api/home/layout")
        others = {c["id"]: False for c in d["cards"] if c["id"] != "memo"}
        self.req("POST", "/api/home/layout", {"visible": others})
        fr.click("#hlDone")
        fr.wait_for_timeout(400)
        self.open_dialog(fr)
        self.row_btn(fr, "memo", ".hl-sw").click()
        fr.wait_for_function("() => document.getElementById('hlMsg').textContent.indexOf('至少留一张') >= 0")
        self.assertEqual(self.row_btn(fr, "memo", ".hl-sw").get_attribute("aria-checked"), "true")
        # 恢复默认（点两次）
        fr.click("#hlReset")
        self.assertIn("再点一次", fr.inner_text("#hlReset"))
        fr.click("#hlReset")
        fr.wait_for_function("() => document.querySelectorAll('.hl-sw[aria-checked=\"true\"]').length === 11")
        fr = self.close_and_reload(fr, pg)
        self.assertEqual(self.grid(fr), GRID_DEFAULT)
        self.wait_cards(fr)
        self.assertTrue(self.no_hscroll(fr))
        pg.screenshot(path=os.path.join(SHOTS, "home-layout-%s.png" % tag), full_page=False)
        self.assertEqual(self.errs, [])

    def test_desktop_flow(self):
        self._flow(1280, 900, False, "desktop")

    def test_mobile_390_flow(self):
        self._flow(390, 844, True, "mobile")

    def test_drag_saves_to_server(self):
        pg, fr = self.page(1280, 900)
        fr.evaluate("""() => { var g=document.getElementById('homeGrid'), a=g.querySelector('[data-card=status]'),
            b=g.querySelector('[data-card=calendar]'); a.dispatchEvent(new DragEvent('dragstart',{bubbles:true,dataTransfer:new DataTransfer()}));
            var r=b.getBoundingClientRect(); b.dispatchEvent(new DragEvent('dragover',{bubbles:true,cancelable:true,clientX:r.left+5,clientY:r.top+5,dataTransfer:new DataTransfer()}));
            a.dispatchEvent(new DragEvent('dragend',{bubbles:true})); }""")
        for _ in range(50):
            try:
                if _saved().get("order", [None])[0] == "status":
                    break
            except (FileNotFoundError, ValueError):
                pass
            pg.wait_for_timeout(100)
        self.assertEqual(_saved()["order"][:2], ["status", "calendar"])
        pg2, fr2 = self.page(390, 844, True)   # 另一台设备（另一个浏览器上下文）看到同样的顺序
        self.assertEqual(self.grid(fr2)[:2], ["status", "calendar"])

    def test_migrate_local_storage(self):
        pg, fr = self.page(1280, 900, local_order=["links", "status", "calendar", "countdown", "weather"])
        self.assertEqual(self.grid(fr)[:5], ["links", "status", "calendar", "countdown", "weather"])
        for _ in range(50):
            if os.path.exists(homelayout.layout_file()):
                break
            pg.wait_for_timeout(100)
        self.assertEqual(_saved()["order"], ["links", "status", "calendar", "countdown", "weather"])
        self.assertTrue(fr.evaluate("() => !!localStorage.getItem('wbp_home_order_v1')"), "本地旧数据不删")
        pg2, fr2 = self.page(390, 844, True)
        self.assertEqual(self.grid(fr2)[:5], ["links", "status", "calendar", "countdown", "weather"])

    def test_pack_disabled_cards_absent(self):
        ext.set_enabled("mindmap", False)
        ext.set_enabled("files", False)
        pg, fr = self.page(390, 844, True)
        g = self.grid(fr)
        self.assertNotIn("pack:mindmap:recent", g)
        self.assertNotIn("pack:files:recent", g)
        self.assertIn("pack:notes:recent", g)
        self.open_dialog(fr)
        ids = fr.evaluate("() => Array.prototype.map.call(document.querySelectorAll('.hl-row'), function(r){return r.getAttribute('data-id')})")
        self.assertNotIn("pack:mindmap:recent", ids)
        self.assertNotIn("pack:files:recent", ids)
        pg.screenshot(path=os.path.join(SHOTS, "home-layout-mobile-packs-off.png"))

    def test_notes_write_new_link(self):
        """随手记小卡的「写一篇」：/?mode=notes&view=new 直接打开新文章编辑器，地址里的 view=new 去掉。"""
        pg, fr = self.page(390, 844, True)
        self.wait_cards(fr)
        fr.evaluate("() => document.querySelector('[data-card=\"pack:notes:recent\"] .hc-act').scrollIntoView({block:'center'})")
        fr.click('[data-card="pack:notes:recent"] .hc-act')
        for _ in range(100):
            nf = next((f for f in pg.frames if f != pg.main_frame and "mode=notes" in f.url), None)
            if nf:
                break
            pg.wait_for_timeout(100)
        nf.wait_for_selector("#nbEdMask.open", timeout=10000)
        self.assertNotIn("view=new", nf.url)
        pg.wait_for_timeout(400)
        pg.screenshot(path=os.path.join(SHOTS, "home-layout-mobile-notes-new.png"))

    def test_collapse_still_works_without_agent_card(self):
        self.req("POST", "/api/home/layout", {"visible": {"agents": False}})
        pg, fr = self.page(1280, 900)
        fr.click("#moreH")
        self.assertTrue(fr.evaluate("() => document.querySelector('.home-wrap').classList.contains('more-closed')"))
        self.assertTrue(fr.locator("#hlEdit").is_visible(), "折叠后「编辑首页」还在")


if __name__ == "__main__":
    unittest.main()
