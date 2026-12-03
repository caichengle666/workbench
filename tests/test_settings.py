"""设置归位回归测试：系统设置（名称/城市/和风/外部链接/状态监控/提醒）在页面上改、立即生效、写回 workbench.json；
插件包的参数和密钥在插件页里改；首页「插件与系统状态」带插件行；老接口照旧。

用法：python3 tests/test_settings.py   （每个用例起一个真实服务进程，在临时目录里跑，不碰仓库数据；复用 test_packs.Server）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import json
import os
import subprocess
import sys
import unittest

from tests.test_packs import Server, demo


def plugins(s):
    return {p["id"]: p for p in s.json("/api/plugin-admin/list")[1]["plugins"]}


class SystemSettingsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server()

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def save(self, section, values):
        return self.s.json("/api/settings/system/save", {"section": section, "values": values})

    def test_page_and_info(self):
        page = self.s.page("settings")
        self.assertIn("系统设置", page)
        self.assertIn('id="sy-list"', page)
        self.assertIn('id="nd-card"', page)           # Navidrome 卡片还在
        st, d = self.s.json("/api/settings/system")
        self.assertEqual(st, 200)
        info = d["system"]
        self.assertEqual(info["title"], "工作台")
        self.assertIn("name", info["city"])
        self.assertEqual(info["brief_hour"], 8)
        self.assertEqual(info["notify_agent"], "muse")
        self.assertFalse(info["qweather"]["has"])

    def test_title(self):
        st, d = self.save("basic", {"title": "测试工作台", "short_name": "测试"})
        self.assertEqual(st, 200, d)
        home = self.s.page()
        self.assertIn("<title>测试工作台</title>", home)
        self.assertIn('content="测试"', home)
        self.assertIn('<span class="lbl">测试工作台</span>', home)
        self.assertEqual(self.s.json("/manifest.webmanifest")[1]["name"], "测试工作台")
        inst = self.s.instance()
        self.assertEqual(inst["title"], "测试工作台")
        self.assertEqual(inst["_from"], "generic", "不认识的键原样保留")
        self.assertEqual(self.save("basic", {"title": "", "short_name": ""})[0], 400)
        self.assertEqual(self.save("basic", {"title": "<b>x</b>", "short_name": "x"})[0], 200)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", self.s.page())
        self.save("basic", {"title": "工作台", "short_name": "工作台"})

    def test_links(self):
        links = [["甲系统", "https://a.example.com/", "说明甲"], ["乙系统", "http://b.example.com", ""]]
        st, d = self.save("links", {"quick_links": links})
        self.assertEqual(st, 200, d)
        home = self.s.page()
        self.assertIn("外部链接", home)
        self.assertLess(home.index("甲系统"), home.index("乙系统"))
        self.assertEqual(self.s.instance()["quick_links"], links)
        st, d = self.save("links", {"quick_links": [links[1], links[0]]})
        home = self.s.page()
        self.assertLess(home.index("乙系统"), home.index("甲系统"))
        self.assertEqual(self.save("links", {"quick_links": [["坏", "javascript:alert(1)", ""]]})[0], 400)
        self.assertEqual(self.save("links", {"quick_links": [["", "https://x.com", ""]]})[0], 400)
        self.assertEqual(self.save("links", {"quick_links": "x"})[0], 400)
        self.assertIn("乙系统", self.s.page(), "坏输入不会改掉原来的")
        self.assertEqual(self.save("links", {"quick_links": []})[0], 200)
        home = self.s.page()
        self.assertNotIn("外部链接</div>", home)
        self.assertIn("系统设置 → 外部链接", home)

    def test_city(self):
        st, d = self.save("city", {"name": "苏州", "lat": "31.3", "lon": "120.62"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["system"]["city"], {"name": "苏州", "lat": 31.3, "lon": 120.62})
        self.assertIn("苏州", self.s.page())
        self.assertEqual(self.s.instance()["city"]["name"], "苏州")
        self.assertEqual(self.save("city", {"name": "x", "lat": "91", "lon": "0"})[0], 400)
        self.assertEqual(self.save("city", {"name": "x", "lat": "abc", "lon": "0"})[0], 400)
        st, d = self.s.json("/api/settings/city-search?q=%E8%8B%8F%E5%B7%9E")   # 沙箱里上游连不上：给人话，不 500
        self.assertIn(st, (200, 502))
        self.save("city", {"name": "北京", "lat": 39.9, "lon": 116.4})

    def test_monitor(self):
        st, d = self.save("monitor", {"services": [["官网", "https://www.example.com/"]], "disks": [["根", "/"], ["临时", "/tmp"]]})
        self.assertEqual(st, 200, d)
        status = self.s.json("/api/system-status")[1]["status"]
        self.assertEqual([x["label"] for x in status["disks"]], ["根", "临时"])
        self.assertEqual(self.save("monitor", {"services": [], "disks": [["坏", "/没有这个目录"]]})[0], 400)
        self.assertEqual(self.save("monitor", {"services": [["x", "ftp://x"]], "disks": []})[0], 400)
        st, d = self.save("monitor", {"services": [], "disks": []})
        self.assertEqual(st, 200, d)
        self.assertEqual([x["label"] for x in self.s.json("/api/system-status")[1]["status"]["disks"]], ["系统盘"], "清空 = 默认系统盘")

    def test_notify(self):
        st, d = self.save("notify", {"brief_hour": 7, "notify_agent": "muse-2"})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["system"]["brief_hour"], 7)
        self.assertEqual(self.save("notify", {"brief_hour": 24, "notify_agent": "muse"})[0], 400)
        self.assertEqual(self.save("notify", {"brief_hour": 8, "notify_agent": "nobody"})[0], 400)
        self.save("notify", {"brief_hour": 8, "notify_agent": "muse"})

    def test_qweather(self):
        st, d = self.s.json("/api/settings/qweather", {"key": "abc", "host": "bad host!"})
        self.assertEqual(st, 400)
        st, d = self.s.json("/api/settings/qweather", {"key": "abcdef1234567890", "host": "https://abc.re.qweatherapi.com/"})
        self.assertEqual(st, 200, d)
        q = d["system"]["qweather"]
        self.assertTrue(q["has"])
        self.assertEqual(q["host"], "abc.re.qweatherapi.com")
        self.assertNotIn("abcdef1234567890", json.dumps(d), "密钥不回传")
        st, d = self.s.json("/api/settings/qweather", {"key": "", "host": "abc.re.qweatherapi.com"})
        self.assertTrue(d["system"]["qweather"]["has"], "留空不改")
        self.assertEqual(oct(os.stat(os.path.join(self.s.dir, "qweather_key")).st_mode & 0o777), "0o600")
        st, d = self.s.json("/api/settings/qweather", {"clear": True})
        self.assertFalse(d["system"]["qweather"]["has"])

    def test_bad_section_and_unauth(self):
        self.assertEqual(self.save("nope", {})[0], 400)
        st, _, _ = self.s.req("POST", "/api/settings/system/save", b'{"section":"basic","values":{"title":"x"}}',
                              {"Content-Type": "application/json"})      # 没有 X-WB 头
        self.assertNotEqual(st, 200)

    def test_restart_keeps_settings(self):
        self.save("links", {"quick_links": [["保留", "https://keep.example.com", ""]]})
        inst = self.s.instance()
        self.assertEqual(inst["quick_links"][0][0], "保留")
        self.save("links", {"quick_links": []})


class PackSettingsTest(unittest.TestCase):
    """插件包的参数和密钥（用测试夹具里的示例包：demo_feed / demo_news 共用 demo_token，demo_ledger 有自己的 demo_key）。"""
    @classmethod
    def setUpClass(cls):
        cls.s = Server(files=demo({"demo_key": "ekey-0000000000\n"}))

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def test_settings_on_plugin_page(self):
        ps = plugins(self.s)
        mk = {x["name"]: x for x in ps["demo_feed"]["settings"]}
        self.assertEqual(set(mk), {"demo_base", "alert_pct", "key:demo_token"})
        self.assertTrue(mk["demo_base"]["env"], "测试里 WB_DEMO_BASE 有值：标成环境变量提供")
        self.assertEqual(mk["alert_pct"]["value"], "1.5")
        self.assertEqual(mk["key:demo_token"]["type"], "secret")
        led = {x["name"]: x for x in ps["demo_ledger"]["settings"]}
        self.assertTrue(led["key:demo_key"]["has"])
        self.assertNotIn("ekey-0000000000", json.dumps(ps), "密钥不回传")
        self.assertIn("demo_news", [p["id"] for p in self.s.json("/api/settings/system")[1]["system"]["plugin_cfg"]])

    def test_save_number_and_key(self):
        st, d = self.s.json("/api/plugin-admin/settings", {"id": "demo_feed", "values": {"alert_pct": "3", "key:demo_token": "ztok-1234567890"}})
        self.assertEqual(st, 200, d)
        self.assertIn("单日变动超 3% 会在聊天里提醒", self.s.page())
        with open(os.path.join(self.s.dir, "demo_token"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "ztok-1234567890", "老位置不变")
        news = {x["name"]: x for x in plugins(self.s)["demo_news"]["settings"]}
        self.assertTrue(news["key:demo_token"]["has"], "共用密钥：看板里填，消息也有")
        self.assertEqual(self.s.json("/api/plugin-admin/settings", {"id": "demo_feed", "values": {"alert_pct": "abc"}})[0], 400)
        self.assertEqual(self.s.json("/api/plugin-admin/settings", {"id": "demo_feed", "values": {"nope": "1"}})[0], 400)
        self.assertEqual(self.s.json("/api/plugin-admin/settings", {"id": "demo_feed", "values": {"key:demo_key": "x"}})[0], 400,
                         "不能借别的包改账本的密钥")
        self.s.json("/api/plugin-admin/settings", {"id": "demo_feed", "values": {"alert_pct": ""}})   # 留空 = 恢复默认
        self.assertIn("单日变动超 1.5% 会在聊天里提醒", self.s.page())

    def test_old_settings_api_still_works(self):
        keys = [k["id"] for k in self.s.json("/api/settings/keys")[1]["keys"]]
        self.assertEqual(keys, ["demo_token", "demo_key"])
        st, d = self.s.json("/api/settings/test", {"id": "demo_key"})
        self.assertEqual(st, 200)
        self.assertFalse(d["ok"])          # 测试里账本连不上，但接口照常回话

    def test_status_has_plugin_rows(self):
        st = self.s.json("/api/system-status")[1]["status"]
        rows = {r["id"]: r for r in st["plugins"]}
        self.assertTrue({"demo_feed", "demo_news", "demo_ledger"}.issubset(rows))
        self.assertNotIn("example", rows, "已删除的小待办示例不应出现在状态页")
        self.assertFalse(rows["demo_ledger"]["ok"], "账本连不上：标异常")
        self.assertEqual([x["name"] for x in st["sources"]], ["看板", "消息", "账本"], "老字段照旧")
        home = self.s.page()
        self.assertIn("插件与系统状态", home)
        self.assertNotIn("系统与服务", home)

    def test_disabled_pack_keys_editable_but_hidden_elsewhere(self):
        self.assertEqual(self.s.json("/api/plugin-admin/disable", {"id": "demo_ledger"})[0], 200)
        try:
            self.assertNotIn("demo_key", [k["id"] for k in self.s.json("/api/settings/keys")[1]["keys"]])
            self.assertNotIn("demo_ledger", [r["id"] for r in self.s.json("/api/system-status")[1]["status"]["plugins"]])
            st, d = self.s.json("/api/plugin-admin/settings", {"id": "demo_ledger", "values": {"key:demo_key": "ekey-new-000000"}})
            self.assertEqual(st, 200, d)       # 没启用也能先把密钥填好
        finally:
            self.s.json("/api/plugin-admin/enable", {"id": "demo_ledger"})


SKILL_PY = ("import app, io, tarfile, json; from wbcore.agent import skill_pack; v, t = skill_pack();"
            "f = tarfile.open(fileobj=io.BytesIO(t)); print(json.dumps({'v': v, 'md': f.extractfile('SKILL.md').read().decode()}))")


def skill_of(s):
    out = subprocess.run([sys.executable, "-c", SKILL_PY], cwd=s.dir, capture_output=True, text=True, timeout=60,
                         env={"PATH": os.environ.get("PATH", ""), "HOME": s.dir, "WB_PASSWORD": "x"})
    return json.loads(out.stdout.strip().splitlines()[-1])


class PluginHomeTest(unittest.TestCase):
    """2026-11-25：插件相关的东西（启用、参数、密钥、删除）都归「插件」页，设置页只留一条入口。"""

    def test_settings_page_only_links_to_plugins(self):
        import webui
        js = webui.SYSTEM_JS
        self.assertNotIn('card("plg"', js, "设置页不再有插件参数卡片")
        self.assertIn('class="widget wb-glass sy-plgo" href="/?mode=plugins"', js)
        self.assertIn("个密钥没填", js)
        self.assertLess(js.index("sy-plgo"), js.index('card("basic"'), "入口放在最上面")

    def test_plugin_card_has_delete_and_missing_keys(self):
        import webui
        js = webui.PLUGINS_JS
        self.assertIn("if(!p.builtin||p.removable)btn='<button class=\"pl-del\"", js, "每个插件（含随仓库的包）启用中也能看到删除")
        self.assertNotIn("内置插件包", js, "不再分「内置插件包」一组")
        self.assertIn('post("/api/plugin-admin/disable",{id:id}).then', js, "启用中的先停用再删")
        self.assertIn("没能停用，所以没删", js)
        self.assertIn("缺 '+miss+' 个密钥", js)


class SkillTextTest(unittest.TestCase):
    def test_legacy_skill_unchanged_generic_clean(self):
        legacy = Server(files=demo({"demo_key": "ekey\n"}))
        generic = Server()
        try:
            md = skill_of(legacy)["md"]
            self.assertIn("# 老部署工作台：值班领消息、回消息", md)
            self.assertIn("你是用户（示例公司，李四）的 AI 助手", md)
            self.assertNotIn("{{", md)
            g = skill_of(generic)
            self.assertNotIn("老部署", g["md"])
            self.assertIn("你是用户的 AI 助手", g["md"])
            st, d = generic.json("/api/settings/system/save", {"section": "basic", "values": {"title": "某工作台", "short_name": "某", "owner": "某公司，张三"}})
            self.assertEqual(st, 200, d)
            g2 = skill_of(generic)
            self.assertIn("你是用户（某公司，张三）的 AI 助手", g2["md"])
            self.assertNotEqual(g["v"], g2["v"], "改了说明 = 新版本，值班自动升级")
        finally:
            legacy.close()
            generic.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
