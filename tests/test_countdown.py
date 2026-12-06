"""首页倒计时：节日可删可加回、自定义的增删、存服务器、顶栏跟着变、坏数据兜底。

用法：python3 tests/test_countdown.py   （真实服务进程 + 临时目录，复用 test_packs.Server）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import json
import os
import unittest
from datetime import date

from wbcore.util import bj_today

from tests.test_packs import Server


class CountdownTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Server()

    @classmethod
    def tearDownClass(cls):
        cls.s.close()

    def save(self, body):
        return self.s.json("/api/countdowns/save", body)

    def tearDown(self):
        self.save({"hidden": [], "items": []})

    def test_default(self):
        st, d = self.s.json("/api/countdowns")
        self.assertEqual(st, 200)
        home = self.s.page()
        self.assertIn('id="cdBoot"', home)
        self.assertIn('<span class="cd-nm">元旦</span>', home)
        self.assertIn('<span class="cd-nm">春节</span>', home)
        self.assertIn('id="cdBuiltin"', home)
        self.assertNotIn("内置节日不用管", home)

    def test_hide_builtin_and_restore(self):
        st, d = self.save({"hidden": ["元旦"], "items": []})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["countdowns"]["hidden"], ["元旦"])
        home = self.s.page()
        self.assertNotIn('<span class="cd-nm">元旦</span>', home)
        self.assertIn('<span class="cd-nm">春节</span>', home)
        self.assertNotIn("距元旦", home, "顶栏也不再显示删掉的节日")
        self.assertIn("距春节", home)
        st, d = self.save({"hidden": ["元旦", "春节"], "items": []})
        home = self.s.page()
        self.assertIn("没有倒计时，点这里添加", home)
        self.assertNotIn("距春节", home)
        self.save({"hidden": [], "items": []})
        self.assertIn('<span class="cd-nm">元旦</span>', self.s.page())

    def test_custom_items_and_topbar(self):
        # 服务端按北京时间算「今天」（wbcore.util.bj_today），测试也必须用同一个日期。
        # 2026-12-06 起服务端用 user_today()（用户设备时区）；这里的服务进程是独立子进程、没有浏览器上报，= 北京，所以仍等于 bj_today()。
        # 原来用 date.today()（机器本地时区，CI/沙箱是 UTC）：北京 0~8 点两边差一天，
        # 「已过 2」会变成「已过 3」、「距交货 3 天」变成 2 天，测试在这段时间必挂。
        today = date.fromisoformat(bj_today())
        soon = date.fromordinal(today.toordinal() + 3).isoformat()
        past = date.fromordinal(today.toordinal() - 2).isoformat()
        st, d = self.save({"hidden": ["元旦", "春节"], "items": [{"name": "过期的", "date": past}, {"name": "<b>交货</b>", "date": soon}]})
        self.assertEqual(st, 200, d)
        home = self.s.page()
        self.assertIn("&lt;b&gt;交货&lt;/b&gt;", home)
        self.assertNotIn("<b>交货</b>", home)
        self.assertIn("已过 2", home)
        self.assertLess(home.index("交货&lt;"), home.index("过期的"), "没到的排在已过的前面")
        self.assertIn("距&lt;b&gt;交货&lt;/b&gt; <b>3</b> 天", home)
        with open(os.path.join(self.s.dir, "data", "countdowns.json"), encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["items"]), 2)

    def test_validation(self):
        bad = [
            {"hidden": "元旦", "items": []},
            {"hidden": [], "items": [{"name": "", "date": "2027-01-01"}]},
            {"hidden": [], "items": [{"name": "x" * 21, "date": "2027-01-01"}]},
            {"hidden": [], "items": [{"name": "x", "date": "2027-13-01"}]},
            {"hidden": [], "items": [{"name": "x", "date": "1800-01-01"}]},
            {"hidden": [], "items": [{"name": "x", "date": "2027-01-01"}] * 51},
        ]
        for b in bad:
            st, d = self.save(b)
            self.assertEqual(st, 400, (b, d))
            self.assertFalse(d["ok"])
        st, d = self.save({"hidden": ["中秋", "元旦", "元旦"], "items": []})
        self.assertEqual(d["countdowns"]["hidden"], ["元旦"], "不认识的节日名丢掉，重复的去掉")

    def test_corrupt_file(self):
        os.makedirs(os.path.join(self.s.dir, "data"), exist_ok=True)
        with open(os.path.join(self.s.dir, "data", "countdowns.json"), "w") as f:
            f.write("{坏了")
        home = self.s.page()
        self.assertIn('<span class="cd-nm">元旦</span>', home, "文件坏了照样显示节日")
        st, d = self.s.json("/api/countdowns")
        self.assertEqual(st, 200)
        self.assertFalse(d["countdowns"]["saved"])

    def test_needs_xwb(self):
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:%d/api/countdowns/save" % self.s.port,
                                     data=b'{"hidden":["\\u5143\\u65e6"],"items":[]}', method="POST",
                                     headers={"Content-Type": "application/json", "Cookie": "wb_sess=" + self.s.cookie})
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            op.open(req, timeout=5)
            code = 200
        except urllib.error.HTTPError as e:
            code = e.code
        self.assertNotEqual(code, 200)


if __name__ == "__main__":
    unittest.main()
