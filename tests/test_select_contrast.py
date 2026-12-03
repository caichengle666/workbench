"""原生下拉选项在浅色/深色主题下保持可读。"""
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

ROOT = REPO_ROOT


class SelectContrastTest(unittest.TestCase):
    def test_shared_workbench_options_use_theme_surface_and_text(self):
        source = (ROOT / "webui.py").read_text(encoding="utf-8")
        match = re.search(r'UI_CSS = r"""(.*?)"""', source, re.S)
        self.assertIsNotNone(match, "UI_CSS block not found")
        css = match.group(1)
        self.assertIn(":root{color-scheme:light;", css)
        self.assertIn("select{color-scheme:inherit;color:var(--text)}", css)
        self.assertIn("option,optgroup{background-color:var(--panel);color:var(--text)}", css)
        self.assertIn("[data-theme=dark]{color-scheme:dark;", css)

    def test_agent_group_manager_uses_custom_theme_matched_listbox(self):
        source = (ROOT / "chat.html").read_text(encoding="utf-8")
        self.assertIn('id="glead" class="glead-native"', source)
        self.assertIn('role="combobox"', source)
        self.assertIn('id="gleadMenu" role="listbox"', source)
        self.assertIn(":root{color-scheme:light;", source)
        self.assertIn("[data-theme=dark]{color-scheme:dark;", source)
        self.assertIn(
            ".dlg select option,.dlg select optgroup{background-color:var(--card);color:var(--ink)}",
            source,
        )
        self.assertIn(".glead-menu{", source)
        self.assertIn("background:var(--card);color:var(--ink)", source)
        self.assertIn("html.glass .dlg .glead-menu{background:rgba(255,255,255,.96)}", source)
        self.assertIn("html.glass[data-theme=dark] .dlg .glead-menu{background:rgba(15,23,42,.96)}", source)
        self.assertIn(".glead-option[aria-selected=true]", source)
        self.assertIn("window.ChatCaretakerPicker.sync()", source)
        self.assertIn("lead:$('glead').value", source, "saveG must keep reading the source select")
        self.assertIn('src="/static/chat-caretaker-picker.js?v=20261125custom1"', source)
        picker = (ROOT / "static" / "chat-caretaker-picker.js").read_text(encoding="utf-8")
        assets = (ROOT / "wbcore" / "views_assets.py").read_text(encoding="utf-8")
        self.assertIn('select.dispatchEvent(new Event("change"', picker)
        self.assertIn("window.ChatCaretakerPicker = { sync: sync, close: close }", picker)
        self.assertIn('"/static/chat-caretaker-picker.js": ("text/javascript; charset=utf-8", "static/chat-caretaker-picker.js")', assets)

    def test_embedded_views_do_not_force_native_controls_to_system_default(self):
        assets = (ROOT / "wbcore" / "views_assets.py").read_text(encoding="utf-8")
        shell = (ROOT / "wbcore" / "views_shell.py").read_text(encoding="utf-8")
        self.assertNotIn("color-scheme:normal!important", assets)
        self.assertNotIn("color-scheme:normal!important", shell)

    def test_page_plugin_sdk_applies_theme_to_native_controls(self):
        source = (ROOT / "wbcore" / "plugins" / "page.py").read_text(encoding="utf-8")
        self.assertIn("document.documentElement.style.colorScheme=th", source)
        self.assertIn('window.addEventListener("storage"', source)
        self.assertIn("select{color:CanvasText}option,optgroup{background-color:Canvas;color:CanvasText}", source)

    def test_calendar_dialog_keeps_its_explicit_theme_matched_option_style(self):
        source = (ROOT / "static" / "calendar-todos.css").read_text(encoding="utf-8")
        self.assertIn(
            ".cal-todo-dialog select option{background-color:var(--panel);color:var(--text)}",
            source,
        )


if __name__ == "__main__":
    unittest.main()
