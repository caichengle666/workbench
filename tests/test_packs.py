"""内置插件包（packs/）回归测试：通用版不带示例内容、老部署自动迁移、启用/停用即时生效、坏包隔离、重名插件不认。

示例包（demo_feed / demo_news / demo_ledger）是测试夹具，只在临时副本里装上，见 DEMO_FILES。

用法：python3 tests/test_packs.py   （只用标准库；每个用例把仓库复制到临时目录、起一个真实服务进程，不碰仓库里的数据）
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
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse

HERE = str(REPO_ROOT)
PW = "Test-pass-123"
SKIP = {".git", "__pycache__", "data", "chat", "cache", "history", "bg_archive", "agent-bus"}
SKIP_FILES = {"auth.json", "sessions.json", "workbench.json", "demo_token", "demo_key", "watch.json", "notify.json",
              "agent_tokens.json", "navidrome.json", "weather.json", "daily_bg.json", "notes.json", "work_records.json"}


# ---- 测试用示例插件包（开源版不带行业包；这几个包只在测试的临时副本里装上）----
# demo_feed / demo_news 共用一个密钥 demo_token 和一个参数 demo_base；demo_ledger 是只读包，有自己的密钥 demo_key。
# 都不联网取数（地址指向 127.0.0.1:9），只用来验证插件包挂载、启用 / 停用、密钥、参数、状态、老部署迁移这些内核机制。
_DEMO_COMMON = '''from wbcore.plugins import packs as ext


def base():
    return ext.setting("demo_base", "http://127.0.0.1:9") or "http://127.0.0.1:9"


def ledger_base():
    return ext.setting("ledger_base", "http://127.0.0.1:9") or "http://127.0.0.1:9"
'''
_DEMO_FEED = '''"""测试用示例包：看板（页面、首页卡片、接口、密钥、参数、数据源）。"""
from packs.demo_feed import common


def card():
    pct = common.ext.setting("alert_pct", 1.5)
    return ('<div class="widget wb-glass s8"><div class="widget-h"><h2>示例看板</h2></div>'
            '<div class="widget-b">看板卡片 · 单日变动超 %g%% 会在聊天里提醒</div></div>' % pct)


def page_html(q):
    return '<div class="widget wb-glass"><div class="widget-b">示例看板页面</div></div>'


def register(r):
    r.nav("demo_feed", "/?mode=demo_feed", "示例看板", "看板", order=10)
    r.page("demo_feed", page_html, "示例看板", shortcut=True)
    r.home("main1", card, order=10, title="示例看板")
    r.get("/api/demo_feed", lambda h, u, q: h.send_json({"ok": True, "data": []}))
    r.api_key("demo_token", "WB_DEMO_TOKEN", "示例令牌", "示例看板、示例消息", "示例服务后台",
              test_url=lambda: common.base() + "/api/ping", order=10)
    r.setting("demo_base", "示例数据源地址", default="http://127.0.0.1:9", type="url", env="WB_DEMO_BASE",
              help="看板和消息共用", order=10)
    r.setting("alert_pct", "提醒阈值（%）", default=1.5, type="number", env="WB_DEMO_ALERT_PCT", order=20)
    r.service("示例服务", lambda: common.base() + "/", order=20)
    r.source("demo_feed", "看板", order=10)
'''
_DEMO_NEWS = '''"""测试用示例包：消息。"""
from packs.demo_feed import common


def card():
    return '<div class="widget wb-glass s8"><div class="widget-h"><h2>示例消息</h2></div><div class="widget-b">没有消息</div></div>'


def register(r):
    r.nav("demo_news", "/?mode=demo_news", "示例消息", "消息", order=20)
    r.page("demo_news", lambda q: '<div class="widget wb-glass"><div class="widget-b">示例消息页面</div></div>', "示例消息")
    r.home("main2", card, order=10, title="示例消息")
    r.get("/api/demo_news", lambda h, u, q: h.send_json({"ok": True, "data": []}))
    r.api_key("demo_token", "WB_DEMO_TOKEN", "示例令牌", "示例看板、示例消息", "示例服务后台",
              test_url=lambda: common.base() + "/api/ping", order=10)
    r.setting("demo_base", "示例数据源地址", default="http://127.0.0.1:9", type="url", env="WB_DEMO_BASE",
              help="看板和消息共用", order=10)
    r.source("demo_news", "消息", order=20)
'''
_DEMO_LEDGER = '''"""测试用示例包：账本（只读）。"""
from packs.demo_feed import common


def kpi():
    return '<div class="g12"><div class="widget wb-glass"><div class="widget-b">账本未取到</div></div></div>'


def register(r):
    r.nav("demo_ledger", "/?mode=demo_ledger", "示例账本", "账本", order=30)
    r.page("demo_ledger", lambda q: '<div class="widget wb-glass"><div class="widget-b">示例账本页面</div></div>', "示例账本")
    r.home("kpi", kpi, order=10, title="示例指标")
    r.get("/api/demo_ledger", lambda h, u, q: h.send_json({"ok": True, "data": {}}))
    r.api_key("demo_key", "WB_DEMO_KEY", "示例账本密钥", "示例账本", "示例账本后台",
              test_url=lambda: common.ledger_base() + "/api/summary", order=20)
    r.setting("ledger_base", "账本地址", default="http://127.0.0.1:9", type="url", env="WB_LEDGER_BASE", order=10)
    r.service("示例账本", lambda: common.ledger_base() + "/healthz", order=10)
    r.source("demo_ledger", "账本", order=30)
    r.capability("data.demo_ledger", lambda a, c: {"ok": True, "data": None}, label="示例账本", desc="只读示例")
'''


def _demo_manifest(pid, name, order, **extra):
    m = {"id": pid, "api_version": 1, "name": name, "version": "1.0.0", "order": order, "desc": "测试用示例包"}
    m.update(extra)
    return json.dumps(m, ensure_ascii=False)


DEMO_FILES = {
    "packs/demo_feed/manifest.json": _demo_manifest("demo_feed", "示例看板", 10),
    "packs/demo_feed/pack.py": _DEMO_FEED,
    "packs/demo_feed/common.py": _DEMO_COMMON,
    "packs/demo_feed/__init__.py": "",
    "packs/demo_news/manifest.json": _demo_manifest("demo_news", "示例消息", 20),
    "packs/demo_news/pack.py": _DEMO_NEWS,
    "packs/demo_news/__init__.py": "",
    "packs/demo_ledger/manifest.json": _demo_manifest("demo_ledger", "示例账本", 30, read_only=True),
    "packs/demo_ledger/pack.py": _DEMO_LEDGER,
    "packs/demo_ledger/__init__.py": "",
    # 老部署样板（机制见 wbcore/config.py）：看到 demo_key / demo_token 文件或 WB_DEMO_* 环境变量就按这个写 workbench.json
    "packs/legacy_instance.json": json.dumps({
        "marks": ["demo_token", "demo_key"], "env": ["WB_DEMO_TOKEN", "WB_DEMO_KEY"],
        "instance": {"title": "老部署工作台", "short_name": "老部署", "owner": "示例公司，李四",
                     "packs": ["demo_feed", "demo_news", "demo_ledger"],
                     "quick_links": [["示例链接", "https://example.com/", "说明"]], "services": []}}, ensure_ascii=False),
}


def demo(extra=None):
    """装上测试用示例包（和老部署样板）的 files 参数。"""
    d = dict(DEMO_FILES)
    d.update(extra or {})
    return d


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Server(object):
    def __init__(self, files=None, env=None, mutate=None):
        self.dir = tempfile.mkdtemp(prefix="wbpk-")
        for name in os.listdir(HERE):
            if name in SKIP or name in SKIP_FILES:
                continue
            src = os.path.join(HERE, name)
            if os.path.isdir(src):
                shutil.copytree(src, os.path.join(self.dir, name), ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, self.dir)
        for rel, text in (files or {}).items():
            p = os.path.join(self.dir, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write(text)
        if mutate:
            mutate(self.dir)
        self.port = free_port()
        e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": self.dir, "TZ": "Asia/Shanghai", "WB_PASSWORD": PW,
             "WB_DEMO_BASE": "http://127.0.0.1:9", "WB_LEDGER_BASE": "http://127.0.0.1:9",
             "http_proxy": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9", "no_proxy": "127.0.0.1,localhost"}
        e.update(env or {})
        self.log = open(os.path.join(self.dir, "server.log"), "w")
        self.proc = subprocess.Popen([sys.executable, "app.py", str(self.port)], cwd=self.dir, env=e,
                                     stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                self.req("GET", "/healthz")
                break
            except Exception:
                time.sleep(0.1)
        self.cookie = ""
        st, hd, _ = self.req("POST", "/login", "password=%s&next=/" % urllib.parse.quote(PW),
                             {"Content-Type": "application/x-www-form-urlencoded"})
        m = re.search(r"wb_sess=([^;]*)", hd.get("set-cookie", ""))
        assert m, "登录失败"
        self.cookie = m.group(1)

    def req(self, method, path, body=None, headers=None):
        h = dict(headers or {})
        if getattr(self, "cookie", ""):
            h["Cookie"] = "wb_sess=" + self.cookie
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
            h.setdefault("X-WB", "1")
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read().decode("utf-8", "replace")
        finally:
            c.close()

    def page(self, mode="home", lazy=True):
        st, _, body = self.req("GET", "/?mode=%s&_wb_player_frame=1" % mode)
        assert st == 200, st
        if mode == "home" and lazy:
            # 2026-11-29 起首页外部数据卡片懒加载（/api/home/cards）：把浏览器随后取回的卡片拼在后面，
            # 这样「首页上显示 X」的断言照旧成立；要看首屏原始 HTML 用 lazy=False。
            ids = ",".join(sorted(set(re.findall(r'data-lz="([a-z0-9]+)"', body))))
            if ids:
                st2, _, txt = self.req("GET", "/api/home/cards?ids=" + ids, None, {"X-WB": "1"})
                assert st2 == 200, st2
                body += "".join(c.get("html", "") for c in json.loads(txt)["cards"].values())
        return body

    def json(self, path, body=None):
        st, _, txt = self.req("POST" if body is not None else "GET", path, body)
        try:
            return st, json.loads(txt)
        except Exception:
            return st, None

    def instance(self):
        with open(os.path.join(self.dir, "workbench.json"), encoding="utf-8") as f:
            return json.load(f)

    def close(self):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except Exception:
            self.proc.kill()
        self.log.close()
        shutil.rmtree(self.dir, ignore_errors=True)


INDUSTRY_WORDS = ("示例看板", "示例消息", "示例账本", "看板卡片", 'nav-sec">外部链接', "老部署")


class PacksTest(unittest.TestCase):
    def test_generic_install_has_no_industry_content(self):
        s = Server(files=demo())
        try:
            self.assertEqual(s.instance().get("_from"), "generic")
            home = s.page()
            for w in INDUSTRY_WORDS:
                self.assertNotIn(w, home, w)
            self.assertIn("Agent", home)
            self.assertIn("便签", home)
            self.assertIn("<title>工作台</title>", home)
            self.assertEqual(s.req("GET", "/api/demo_feed")[0], 404)
            self.assertEqual(s.req("GET", "/api/demo_ledger")[0], 404)
            self.assertNotIn('href="/?mode=demo_news"', home)
            self.assertIn("<h1>", s.page("demo_feed"))             # 没启用的页面退回首页，不报错
            self.assertNotIn("示例看板", s.page("demo_feed"))
            self.assertEqual(s.json("/api/settings/keys")[1]["keys"], [])
            st = s.json("/api/system-status")[1]["status"]
            self.assertEqual(st["sources"], [])
            rows = {r["id"]: r for r in s.json("/api/plugin-admin/list")[1]["plugins"]}
            for pid in ("demo_feed", "demo_news", "demo_ledger", "mindmap", "mail", "files", "notes"):
                self.assertTrue(rows[pid]["builtin"])
                self.assertEqual(rows[pid]["status"], "off")
            st, man = s.json("/manifest.webmanifest")
            self.assertEqual(man["name"], "工作台")
            self.assertEqual([x["name"] for x in man["shortcuts"]], ["Agent 聊天"])
            self.assertNotIn('href="/?mode=mindmap"', s.page())
            self.assertEqual(s.req("GET", "/api/mindmap")[0], 404)
            self.assertEqual(s.req("GET", "/static/mindmap.js")[0], 404)
        finally:
            s.close()

    def test_mindmap_legacy_data_enables_plugin_and_disable_preserves_data(self):
        legacy = {"schema_version": 1, "revision": 7, "title": "旧实例导图",
                  "nodes": [{"id": "a" * 32, "text": "保留的数据", "x": 123, "y": 456, "color": "teal"}],
                  "edges": []}
        raw = json.dumps(legacy, ensure_ascii=False, separators=(",", ":"))
        s = Server(files={"data/mindmap.json": raw})
        try:
            rows = {r["id"]: r for r in s.json("/api/plugin-admin/list")[1]["plugins"]}
            self.assertEqual(rows["mindmap"]["status"], "on")
            self.assertTrue(rows["mindmap"]["builtin"])
            self.assertEqual(rows["mindmap"]["manager_group"], "mine")
            self.assertIn('href="/?mode=mindmap"', s.page())
            self.assertIn("思维导图", s.page("mindmap"))
            status, data = s.json("/api/mindmap")
            self.assertEqual(status, 200)
            self.assertEqual(data["map"], legacy)
            self.assertIn("思维导图", [x["name"] for x in s.json("/manifest.webmanifest")[1]["shortcuts"]])
            # 多张导图（2026-11-30）：第一次读就把旧 data/mindmap.json 迁成 data/mindmaps/main.json，原文件改名留备份
            self.assertFalse(os.path.exists(os.path.join(s.dir, "data", "mindmap.json")))
            with open(os.path.join(s.dir, "data", "mindmap.json.migrated"), "rb") as f:
                self.assertEqual(f.read(), raw.encode("utf-8"))
            with open(os.path.join(s.dir, "data", "mindmaps", "main.json"), "rb") as f:
                before = f.read()

            self.assertEqual(s.json("/api/plugin-admin/disable", {"id": "mindmap"})[0], 200)
            self.assertNotIn('href="/?mode=mindmap"', s.page())
            self.assertEqual(s.req("GET", "/?mode=mindmap&_wb_player_frame=1")[0], 200)
            self.assertNotIn("mmCanvas", s.page("mindmap"))
            self.assertEqual(s.req("GET", "/api/mindmap")[0], 404)
            self.assertEqual(s.req("GET", "/static/mindmap.js")[0], 404)
            self.assertNotIn("思维导图", [x["name"] for x in s.json("/manifest.webmanifest")[1]["shortcuts"]])
            with open(os.path.join(s.dir, "data", "mindmaps", "main.json"), "rb") as f:
                self.assertEqual(f.read(), before)

            self.assertEqual(s.json("/api/plugin-admin/enable", {"id": "mindmap"})[0], 200)
            status, data = s.json("/api/mindmap")
            self.assertEqual(status, 200)
            self.assertEqual(data["map"], legacy)
            with open(os.path.join(s.dir, "data", "mindmaps", "main.json"), "rb") as f:
                self.assertEqual(f.read(), before)
        finally:
            s.close()

    def test_explicit_mindmap_disable_overrides_legacy_data_marker(self):
        raw = json.dumps({"schema_version": 1, "revision": 0, "title": "保留",
                          "nodes": [], "edges": []})
        state = json.dumps({"packs": {"mindmap": False}})
        s = Server(files={"data/mindmap.json": raw, "data/plugins_state.json": state})
        try:
            rows = {r["id"]: r for r in s.json("/api/plugin-admin/list")[1]["plugins"]}
            self.assertEqual(rows["mindmap"]["status"], "off")
            self.assertEqual(s.req("GET", "/api/mindmap")[0], 404)
            self.assertNotIn('href="/?mode=mindmap"', s.page())
            with open(os.path.join(s.dir, "data", "mindmap.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["title"], "保留")
        finally:
            s.close()

    def test_enable_disable_takes_effect_immediately(self):
        s = Server(files=demo())
        try:
            st, out = s.json("/api/plugin-admin/enable", {"id": "demo_feed"})
            self.assertEqual(st, 200, out)
            home = s.page()
            self.assertIn("示例看板", home)
            self.assertIn("看板卡片", home)
            self.assertNotIn("示例账本", home)
            self.assertEqual(s.req("GET", "/api/demo_feed")[0], 200)
            self.assertIn("示例看板页面", s.page("demo_feed"))
            self.assertEqual([k["id"] for k in s.json("/api/settings/keys")[1]["keys"]], ["demo_token"])
            st, out = s.json("/api/plugin-admin/enable", {"id": "demo_ledger"})
            self.assertEqual(st, 200, out)
            home = s.page()
            self.assertIn("账本未取到", home)                    # 首页 KPI 行出来了
            self.assertEqual([k["id"] for k in s.json("/api/settings/keys")[1]["keys"]], ["demo_token", "demo_key"])
            self.assertEqual(s.json("/api/plugin-admin/disable", {"id": "demo_feed"})[0], 200)
            self.assertEqual(s.json("/api/plugin-admin/disable", {"id": "demo_ledger"})[0], 200)
            home = s.page()
            for w in ("示例看板", "看板卡片", "账本未取到"):
                self.assertNotIn(w, home)
            self.assertEqual(s.req("GET", "/api/demo_feed")[0], 404)
            with open(os.path.join(s.dir, "data", "plugins_state.json"), encoding="utf-8") as f:
                self.assertEqual(json.load(f)["packs"], {"demo_feed": False, "demo_ledger": False})
        finally:
            s.close()

    def test_pack_can_be_removed_and_restored(self):
        """随仓库的包（这里用示例包）也能删：先停用；删了不显示、不能启用、接口没了；回收站恢复后是停用状态。"""
        s = Server(files=demo({"demo_key": "ekey\n"}))   # 老部署：三个示例包默认启用
        try:
            ids = lambda: [p["id"] for p in s.json("/api/plugin-admin/list")[1]["plugins"]]
            self.assertIn("demo_ledger", ids())
            st, d = s.json("/api/plugin-admin/uninstall", {"id": "demo_ledger"})
            self.assertEqual(st, 400, "启用中的要先停用")
            self.assertIn("先停用", d["msg"])
            self.assertEqual(s.json("/api/plugin-admin/disable", {"id": "demo_ledger"})[0], 200)
            st, d = s.json("/api/plugin-admin/uninstall", {"id": "demo_ledger", "with_data": True})
            self.assertEqual(st, 200, d)
            self.assertNotIn("demo_ledger", [p["id"] for p in d["plugins"]])
            tr = [t for t in d["trash"] if t.get("pack")]
            self.assertEqual([t["name"] for t in tr], ["pack:demo_ledger"])
            self.assertEqual(tr[0]["label"], "示例账本")
            self.assertTrue(os.path.isdir(os.path.join(s.dir, "packs", "demo_ledger")), "代码文件不动")
            self.assertTrue(os.path.exists(os.path.join(s.dir, "demo_key")), "数据和密钥原地保留")
            self.assertNotIn("示例账本", s.page())
            self.assertEqual(s.req("GET", "/api/demo_ledger")[0], 404)
            st, d = s.json("/api/plugin-admin/enable", {"id": "demo_ledger"})
            self.assertEqual(st, 400, "删掉的不能直接启用")
            self.assertIn("回收站", d["msg"])
            plg = s.page("plugins")
            self.assertNotIn("内置插件包", plg)
            import webui
            self.assertIn("p.removable", webui.PLUGINS_JS)
            st, d = s.json("/api/plugin-admin/restore", {"name": "pack:demo_ledger"})
            self.assertEqual(st, 200, d)
            self.assertIn("停用", d["msg"])
            row = [p for p in d["plugins"] if p["id"] == "demo_ledger"][0]
            self.assertEqual(row["status"], "off")
            self.assertTrue(row["removable"])
            self.assertFalse([t for t in d["trash"] if t.get("pack")])
            self.assertEqual(s.json("/api/plugin-admin/restore", {"name": "pack:demo_ledger"})[0], 400)
            self.assertEqual(s.json("/api/plugin-admin/restore", {"name": "pack:../x"})[0], 400)
            self.assertEqual(s.json("/api/plugin-admin/enable", {"id": "demo_ledger"})[0], 200)
            self.assertIn("示例账本", s.page())
            # 再删一次 → 回收站里彻底删除：不再出现、不能恢复、不能启用
            s.json("/api/plugin-admin/disable", {"id": "demo_ledger"})
            self.assertEqual(s.json("/api/plugin-admin/uninstall", {"id": "demo_ledger"})[0], 200)
            st, d = s.json("/api/plugin-admin/purge", {"name": "pack:demo_ledger"})
            self.assertEqual(st, 200, d)
            self.assertFalse([t for t in d["trash"] if t.get("pack")])
            self.assertNotIn("demo_ledger", [p["id"] for p in d["plugins"]])
            self.assertEqual(s.json("/api/plugin-admin/restore", {"name": "pack:demo_ledger"})[0], 400)
            self.assertEqual(s.json("/api/plugin-admin/purge", {"name": "pack:demo_ledger"})[0], 400)
            self.assertEqual(s.json("/api/plugin-admin/enable", {"id": "demo_ledger"})[0], 400)
        finally:
            s.close()

    def test_legacy_deployment_keeps_everything(self):
        s = Server(files=demo({"demo_key": "ekey\n"}))
        try:
            inst = s.instance()
            self.assertEqual(inst["_from"], "legacy")
            self.assertEqual(inst["packs"], ["demo_feed", "demo_news", "demo_ledger"])
            home = s.page()
            for w in ("老部署工作台", "示例看板", "示例消息", "账本未取到", "外部链接", "看板卡片"):
                self.assertIn(w, home)
            self.assertLess(home.index("示例看板"), home.index("示例消息"))
            self.assertLess(home.index("示例消息"), home.index("示例账本"))
            self.assertEqual([k["id"] for k in s.json("/api/settings/keys")[1]["keys"]], ["demo_token", "demo_key"])
            names = [x["name"] for x in s.json("/api/system-status")[1]["status"]["sources"]]
            self.assertEqual(names, ["看板", "消息", "账本"])
        finally:
            s.close()

    def test_env_token_counts_as_legacy(self):
        s = Server(files=demo(), env={"WB_DEMO_TOKEN": "ztok"})
        try:
            self.assertEqual(s.instance()["_from"], "legacy")
        finally:
            s.close()

    def test_without_legacy_sample_always_generic(self):
        """开源版不带老部署样板：就算有老部署留下的文件，也只生成通用版。"""
        s = Server(files={"demo_key": "ekey\n"})
        try:
            self.assertEqual(s.instance()["_from"], "generic")
        finally:
            s.close()

    def test_broken_pack_is_isolated(self):
        s = Server(files=demo({"demo_key": "ekey\n", "packs/demo_news/pack.py": "raise RuntimeError('坏了')\n"}))
        try:
            rows = {r["id"]: r for r in s.json("/api/plugin-admin/list")[1]["plugins"]}
            self.assertEqual(rows["demo_news"]["status"], "error")
            self.assertEqual(rows["demo_feed"]["status"], "on")
            home = s.page()
            self.assertIn("示例看板", home)
            self.assertNotIn('href="/?mode=demo_news"', home)
            self.assertEqual(s.req("GET", "/api/demo_news")[0], 404)
            st, out = s.json("/api/plugin-admin/enable", {"id": "demo_news"})
            self.assertEqual(st, 400)
        finally:
            s.close()

    def test_broken_render_does_not_break_page(self):
        feed = DEMO_FILES["packs/demo_feed/pack.py"]
        feed = feed.replace("def card():", "def card():\n    raise ValueError('x')", 1)
        feed = feed.replace("def page_html(q):", "def page_html(q):\n    raise ValueError('x')", 1)
        s = Server(files=demo({"demo_key": "ekey\n", "packs/demo_feed/pack.py": feed}))
        try:
            home = s.page()
            self.assertIn("示例消息", home)
            self.assertIn("这个页面出错了", s.page("demo_feed"))
        finally:
            s.close()

    def test_plugin_cannot_take_pack_id(self):
        mf = json.dumps({"id": "mindmap", "name": "冒充", "desc": "", "version": "1", "api_version": 1})
        s = Server(files={"plugins/mindmap/manifest.json": mf})
        try:
            rows = [r for r in s.json("/api/plugin-admin/list")[1]["plugins"] if r["id"] == "mindmap"]
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["builtin"])
        finally:
            s.close()

    def test_sidebar_is_one_level_only(self):
        """导航规矩：侧栏只放一级入口。包传了 nav(sub=) 也不渲染（启动日志提示一次）；子导航和筛选都在页面顶部。"""
        ledger = DEMO_FILES["packs/demo_ledger/pack.py"].replace(
            'r.nav("demo_ledger", "/?mode=demo_ledger", "示例账本", "账本", order=30',
            'r.nav("demo_ledger", "/?mode=demo_ledger", "示例账本", "账本", sub=lambda *a: \'<div class="nav-sub">偷挂子菜单</div>\', order=30', 1)
        s = Server(files=demo({"demo_key": "ekey\n", "packs/demo_ledger/pack.py": ledger}))
        try:
            for mode in ("home", "demo_news", "demo_feed", "demo_ledger", "agent", "agent&view=connect", "plugins", "records", "settings"):
                html = s.page(mode)
                self.assertNotIn("nav-sub", html, mode)
                self.assertNotIn("偷挂子菜单", html, mode)
            self.assertEqual(s.req("GET", "/?mode=demo_news&_wb_player_frame=1")[0], 200)
            s.log.flush()
            with open(os.path.join(s.dir, "server.log"), encoding="utf-8") as f:
                log = f.read()
            self.assertEqual(log.count("demo_ledger：nav(sub=) 已不显示"), 1, log[-800:])
            st, _, sdk = s.req("GET", "/plugin-sdk.js")
            self.assertEqual(st, 200)
            for w in ("tabs:tabs", ".seg-tabs{", "data-wb-theme", "prefers-color-scheme"):
                self.assertIn(w, sdk)
        finally:
            s.close()

    def test_login_next_is_attribute_escaped(self):
        s = Server()
        try:
            body = urllib.parse.urlencode({"password": "wrong", "next": '/" x="'})
            status, _, html = s.req("POST", "/login", body, {"Content-Type": "application/x-www-form-urlencoded"})
            self.assertEqual(status, 401)
            self.assertIn('value="/&quot; x=&quot;"', html)
            self.assertNotIn('" x="', html, "next 不能注入隐藏 input 的新属性")
        finally:
            s.close()

    def test_seg_tabs_helper(self):
        sys.path.insert(0, HERE)
        from wbcore.util import seg_tabs
        from wbcore import views_pages
        self.assertIs(views_pages.seg_tabs, seg_tabs, "老引用继续可用")
        self.assertEqual(seg_tabs([], "", "x"), "")
        self.assertEqual(seg_tabs(None, "", "x"), "")
        self.assertEqual(seg_tabs([("a", "/x", "", "")], "a", "x"), "", "没有文字的项跳过")
        h = seg_tabs([("a", '/?q="1"', "<b>甲</b>", ""), ("b", "/b", "乙", '2 个"离线"'), ("c", None, "丙")], "b", '标"签')
        self.assertIn('aria-label="标&quot;签"', h)
        self.assertIn('href="/?q=&quot;1&quot;">&lt;b&gt;甲&lt;/b&gt;</a>', h)
        self.assertIn('<a href="/b" class="on" aria-current="page">乙<i class="rd" title="2 个&quot;离线&quot;"></i></a>', h)
        self.assertIn('<a href="#">丙</a>', h, "三元组、空链接都能容错")
        self.assertEqual(h.count("aria-current"), 1)

    def test_kernel_has_no_industry_code(self):
        bad = re.compile(r"/api/market|/api/erp|packs\.(market|news|erp|common)\b")
        hits = []
        for name in sorted(os.listdir(os.path.join(HERE, "wbcore"))):
            if name.endswith(".py"):
                with open(os.path.join(HERE, "wbcore", name), encoding="utf-8") as f:
                    for i, line in enumerate(f, 1):
                        if bad.search(line):
                            hits.append("%s:%d %s" % (name, i, line.strip()[:80]))
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
