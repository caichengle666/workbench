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
import re
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


PROJECT = REPO_ROOT
CHAT = (PROJECT / "chat.html").read_text(encoding="utf-8")
STYLE = re.search(r"<style[^>]*>(.*?)</style>", CHAT, re.S).group(1)
PICKER_JS = PROJECT / "static" / "chat-caretaker-picker.js"

FIXTURE = '''
<div class="mask" style="display:flex"><div class="dlg">
  <div class="grow">
    <div class="glead-field"><span>管家</span><div class="glead-picker" id="gleadPicker">
      <select id="glead" class="glead-native" tabindex="-1" aria-hidden="true">
        <option value="">不设（大家都回）</option>
        <option value="agent-1" selected>成员一</option>
        <option value="agent-2">成员二</option>
      </select>
      <button type="button" class="glead-trigger" id="gleadTrigger" role="combobox"
        aria-haspopup="listbox" aria-controls="gleadMenu" aria-expanded="false" aria-label="管家">
        <span id="gleadValue"></span><span class="glead-caret" aria-hidden="true">▾</span>
      </button>
      <div class="glead-menu" id="gleadMenu" role="listbox" aria-label="选择群聊管家" hidden></div>
    </div></div>
  </div>
</div></div>
'''


@unittest.skipIf(sync_playwright is None, "Playwright is not installed")
class ChatCaretakerPickerTest(unittest.TestCase):
    def test_theme_colors_keyboard_dynamic_members_and_saved_value(self):
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(
                executable_path="/usr/bin/chromium",
                headless=True,
                args=["--no-sandbox"],
            )
            page = browser.new_page(viewport={"width": 900, "height": 760})
            for theme, surface, text, selected in (
                ("light", "rgba(255, 255, 255, 0.96)", "rgb(30, 41, 59)", "rgb(230, 244, 242)"),
                ("dark", "rgba(15, 23, 42, 0.96)", "rgb(226, 232, 240)", "rgb(15, 46, 44)"),
            ):
                document = (
                    '<!doctype html><html class="glass" data-theme="%s"><head><meta charset="utf-8">'
                    '<style>%s</style></head><body>%s</body></html>' % (theme, STYLE, FIXTURE)
                )
                page.set_content(document)
                page.emulate_media(color_scheme="dark" if theme == "dark" else "light")
                page.add_script_tag(path=str(PICKER_JS))

                trigger = page.locator("#gleadTrigger")
                menu = page.locator("#gleadMenu")
                trigger.click()
                self.assertTrue(menu.is_visible(), theme + " popup should open")
                self.assertEqual(menu.evaluate("e => getComputedStyle(e).backgroundColor"), surface)
                self.assertEqual(menu.evaluate("e => getComputedStyle(e).color"), text)
                selected_item = menu.locator('[aria-selected="true"]')
                self.assertEqual(selected_item.evaluate("e => getComputedStyle(e).backgroundColor"), selected)
                self.assertEqual(selected_item.evaluate("e => getComputedStyle(e).color"), text)

                # Click selection updates the existing native select that saveG() reads.
                menu.get_by_role("option", name="成员二").click()
                self.assertEqual(page.locator("#glead").input_value(), "agent-2")
                self.assertEqual(page.locator("#gleadValue").inner_text(), "成员二")
                self.assertFalse(menu.is_visible())

                # Arrow navigation and Enter work without a pointer.
                trigger.click()
                page.keyboard.press("ArrowUp")
                page.keyboard.press("Enter")
                self.assertEqual(page.locator("#glead").input_value(), "agent-1")

                # Rebuilt options from group-member changes are reflected on the next open.
                page.locator("#glead").evaluate(
                    "s => { const o=document.createElement('option'); o.value='agent-3'; "
                    "o.textContent='新增成员'; s.appendChild(o); }"
                )
                page.evaluate("window.ChatCaretakerPicker.sync()")
                trigger.click()
                menu.get_by_role("option", name="新增成员").click()
                self.assertEqual(page.locator("#glead").input_value(), "agent-3")
                self.assertEqual(page.locator("#gleadValue").inner_text(), "新增成员")
        finally:
            if browser:
                browser.close()
            playwright.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
