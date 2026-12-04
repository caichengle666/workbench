"""全站下拉列表（2026-12-04，static/wb-common.js selInit）：桌面鼠标点 <select> 弹半透明毛玻璃列表，选中浅蓝；
选了照常触发 input/change；Esc / 点外面关闭；模态 <dialog> 里也能用；multiple、data-native 不接管。"""
import os, tempfile, unittest
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))

ROOT = str(REPO_ROOT)
try:
    from playwright.sync_api import sync_playwright
except Exception:   # pragma: no cover
    sync_playwright = None

PAGE = """<!DOCTYPE html><html data-theme="%s"><head><meta charset="utf-8"><style>
body{background:linear-gradient(120deg,#7a4b2a,#c08040);color:#e2e8f0;font-family:sans-serif;margin:0;padding:20px}
select{width:200px;height:28px}dialog{transform:perspective(600px) rotateX(2deg)}</style></head><body>
<select id="a"><option value="nd">Navidrome</option><option value="ne">网易云</option><optgroup label="组"><option value="x">组里一项</option><option value="y" disabled>不可选</option></optgroup></select>
<select id="m" multiple><option>1</option><option>2</option></select>
<select id="n" data-native><option>1</option><option>2</option></select>
<button id="out">外面</button>
<dialog id="dl"><select id="b"><option value="1">一</option><option value="2">二</option></select></dialog>
<script src="file://%s"></script>
<script>window.log=[];document.getElementById("a").addEventListener("change",function(e){log.push("change:"+e.target.value);});
document.getElementById("a").addEventListener("input",function(e){log.push("input:"+e.target.value);});</script>
</body></html>"""


@unittest.skipIf(sync_playwright is None, "需要 playwright")
class WbSelectTest(unittest.TestCase):
    def page(self, p, theme="dark"):
        d = tempfile.mkdtemp()
        f = os.path.join(d, "t.html")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(PAGE % (theme, os.path.join(ROOT, "static", "wb-common.js")))
        b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/bin/chromium"))
        pg = b.new_page(viewport={"width": 600, "height": 400})
        pg.goto("file://" + f)
        return b, pg

    def test_menu_pick_events_close(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            try:
                pg.click("#a")
                self.assertEqual(pg.locator(".wb-sel-menu").count(), 1)
                self.assertEqual(pg.locator(".wb-sel-menu .wb-sel-o").count(), 4)
                self.assertIn("cur", pg.locator(".wb-sel-menu .wb-sel-o").nth(0).get_attribute("class"))
                bg = pg.eval_on_selector(".wb-sel-menu", "m => getComputedStyle(m).backgroundColor")
                self.assertIn("0.5", bg)   # 暗色：半透明浅一档的灰蓝，不是实心深色
                cur = pg.eval_on_selector(".wb-sel-o.cur", "m => getComputedStyle(m).backgroundColor")
                self.assertEqual(cur, "rgb(147, 197, 253)")   # 选中仍是浅蓝
                pg.click(".wb-sel-menu .wb-sel-o >> text=网易云")
                self.assertEqual(pg.locator(".wb-sel-menu").count(), 0)
                self.assertEqual(pg.eval_on_selector("#a", "s => s.value"), "ne")
                self.assertEqual(pg.evaluate("log"), ["input:ne", "change:ne"])
                pg.click("#a"); pg.click(".wb-sel-o >> text=不可选", force=True)
                self.assertEqual(pg.eval_on_selector("#a", "s => s.value"), "ne")   # 禁用项点了不变
                pg.click("#out")
                self.assertEqual(pg.locator(".wb-sel-menu").count(), 0)
                pg.click("#a"); pg.keyboard.press("ArrowDown"); pg.keyboard.press("Enter")
                self.assertEqual(pg.eval_on_selector("#a", "s => s.value"), "x")
                pg.click("#a"); pg.keyboard.press("Escape")
                self.assertEqual(pg.locator(".wb-sel-menu").count(), 0)
                pg.click("#n", force=True)
                self.assertEqual(pg.locator(".wb-sel-menu").count(), 0)   # data-native 不接管
            finally:
                b.close()

    def test_light_theme_and_dialog(self):
        with sync_playwright() as p:
            b, pg = self.page(p, "light")
            try:
                pg.click("#a")
                bg = pg.eval_on_selector(".wb-sel-menu", "m => getComputedStyle(m).backgroundColor")
                self.assertTrue(bg.startswith("rgba(255, 255, 255"), bg)
                pg.keyboard.press("Escape")
                pg.evaluate("document.getElementById('dl').showModal()")
                pg.click("#b")
                pg.click(".wb-sel-menu .wb-sel-o >> text=二")
                self.assertEqual(pg.eval_on_selector("#b", "s => s.value"), "2")
            finally:
                b.close()


    def test_closed_state_translucent(self):
        """收起态统一：半透明底、无系统箭头，自绘箭头；data-native 不动；各页 .xx select 的实心底被压过。"""
        with sync_playwright() as p:
            b, pg = self.page(p)
            try:
                pg.add_style_tag(content=".x select{background:#0b1220}")
                pg.evaluate("document.body.className='x'")
                st = pg.eval_on_selector("#a", "s => {var c=getComputedStyle(s);return [c.backgroundColor,c.appearance,c.backgroundImage]}")
                self.assertIn("0.5", st[0])   # 暗色：半透明深底（透壁纸，保字色对比）
                self.assertEqual(st[1], "none")
                self.assertIn("linear-gradient", st[2])
                nat = pg.eval_on_selector("#n", "s => getComputedStyle(s).backgroundColor")
                self.assertEqual(nat, "rgb(11, 18, 32)")
                pg.screenshot(path="/tmp/sel-closed-dark.png")
            finally:
                b.close()

if __name__ == "__main__":
    unittest.main()
