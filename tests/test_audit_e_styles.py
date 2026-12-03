"""E批壁纸表面与层级回归测试（M7/L7/L8/L9/L10）。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
from pathlib import Path
import re
import unittest

ROOT = REPO_ROOT

def src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")

class AuditEStyleTest(unittest.TestCase):
    def test_shared_surface_classes_are_available(self):
        css = src("webui.py")
        self.assertIn("body.has-bg .wb-solid{background:rgba(255,255,255,.96)}", css)
        self.assertIn("[data-theme=dark] body.has-bg .wb-solid{background:rgba(18,26,43,.96)}", css)
        self.assertIn("body.has-bg .wb-sub-pill{", css)
        self.assertIn("[data-theme=dark] body.has-bg .wb-sub-pill{", css)

    def test_glass_filter_requires_explicit_top_level_marker(self):
        shell = src("wbcore/views_shell.py")
        self.assertIn("body.has-bg .wb-glass", shell)
        self.assertNotIn(".topbar,.card,.kc,.kpi,.widget,.mk-wrap,.empty,.st-bar", shell)
        self.assertNotIn("body.has-bg .empty{backdrop-filter", shell)
        self.assertNotIn("body.has-bg .st-bar{backdrop-filter", shell)
        for rel in ("wbcore/views_home.py", "wbcore/views_pages.py"):
            self.assertIn("wb-glass", src(rel), rel)
        home = src("wbcore/views_home.py")
        self.assertIn('class="widget-h"', home)
        self.assertIn('class="widget-b"', home)
        self.assertNotIn('class="widget wb-glass-h"', home)
        self.assertNotIn('class="widget wb-glass-b"', home)

    def test_solid_dialogs_and_readable_subpill_markup(self):
        for rel, cls in (("wbcore/views_home.py", "cal-todo-dialog"),
                         ("packs/files/views.py", "fq-dlg wb-solid"),
                         ("packs/mail/views.py", "wbm-dlg wb-solid"),
                         ("static/backup.js", "bk-box wb-solid"),
                         ("static/wb-handoff.js", "wbh-box wb-solid"),
                         ("chat.html", "dlg wb-solid")):
            self.assertIn(cls, src(rel), rel)
        for rel in ("packs/notes/views.py", "packs/notes/static/notes.js", "packs/mindmap/views.py",
                    "packs/files/views.py", "packs/files/static/files.js", "packs/files/static/files-clip.js",
                    "packs/mail/views.py", "packs/mail/static/mail.js"):
            self.assertIn("wb-sub-pill", src(rel), rel)
        self.assertNotIn("body.has-bg .fq-dlg{", src("packs/files/static/files.css"))
        self.assertNotIn("body.has-bg .wbm-dlg{", src("packs/mail/static/mail.css"))

    def test_every_modal_box_is_solid_or_glass(self):
        """返工 R-2：凡是 .cd-modal-box 都必须带 wb-solid 或 wb-glass，否则有壁纸时弹窗半透明、后面的字透上来。"""
        files = ["webui.py", "chat.html"] + [str(p.relative_to(ROOT)) for d in ("wbcore", "static", "packs")
                                             for p in (ROOT / d).rglob("*") if p.suffix in (".py", ".js", ".html")]
        bad = []
        for rel in files:
            for m in re.finditer(r'class=\\?["\']([^"\'\\]*\bcd-modal-box\b[^"\'\\]*)', src(rel)):
                cls = m.group(1).split()
                if "cd-modal-box" in cls and not ({"wb-solid", "wb-glass"} & set(cls)):
                    bad.append("%s: %s" % (rel, m.group(1)))
        self.assertEqual(bad, [])
        for rel, cls in (("static/agent-confirm.js", "cd-modal-box wb-solid wb-glass ac-box"),
                         ("static/agent-actions.js", "cd-modal-box wb-solid wb-glass aa-cbox"),
                         ("static/rules.js", "cd-modal-box wb-solid wb-glass rl-box"),
                         ("webui.py", "cd-modal-box wb-solid wb-glass ak-card ms-box")):
            self.assertIn(cls, src(rel), rel)

    def test_js_generated_top_level_cards_are_glass(self):
        """返工 R-2：设置、插件、Agent 页、联动规则由 JS 生成的顶层卡片要带 wb-glass。"""
        ui = src("webui.py")
        for cls in ('widget wb-glass cx-card cx-edit', 'widget wb-glass cx-card"', 'widget wb-glass ak-card sy-card',
                    'widget wb-glass sy-plgo', 'widget wb-glass ak-card pl-card" id="pl-', 'widget wb-glass ak-card pl-card pl-dr',
                    'widget wb-glass ak-card pl-card pl-trash', 'widget wb-glass empty'):
            self.assertIn(cls, ui, cls)
        self.assertNotRegex(ui, r'class="widget (cx-card|ak-card|sy-plgo|empty)')
        self.assertEqual(src("static/rules.js").count('<section class="widget wb-glass rl-sec'), 2)

    def test_big_mail_empty_state_is_not_a_pill(self):
        """返工 R-3：「还没有邮箱账号」大空状态不套胶囊，只给说明那一行加。"""
        js = src("packs/mail/static/mail.js")
        self.assertNotIn("wb-sub-pill big", js)
        self.assertNotRegex(js, r'wbm-empty[^"]*wb-sub-pill[^"]*big|wbm-empty big[^"]*wb-sub-pill')
        self.assertEqual(js.count('<div class="wbm-empty big"><b>还没有邮箱账号</b><p class="wb-sub-pill">'), 2)
        self.assertIn(".wbm-empty.big p.wb-sub-pill{margin:4px auto 10px}", src("packs/mail/static/mail.css"))

    def test_l8_l10_leftovers(self):
        """返工 L8/L10 补完：导图顶部小标套胶囊；页面级顶层 .empty / .card 带 wb-glass。"""
        mm = src("packs/mindmap/views.py")
        self.assertIn('<div class="mm-eyebrow wb-sub-pill">工作台工具</div>', mm)
        self.assertIn('<label class="mm-title-label wb-sub-pill" for="mmTitle">导图名称</label>', mm)
        self.assertIn("body.has-bg .mm-title-label.wb-sub-pill{display:none}", src("packs/mindmap/static/mindmap.css"))
        self.assertIn('<div class="empty wb-glass">这个页面出错了', src("wbcore/views_shell.py"))
        self.assertIn('<div class="wr-list" id="wrList"><div class="empty wb-glass">', src("wbcore/views_home.py"))

    def test_modal_layer_and_mindmap_zoom_placement(self):
        confirm = src("static/agent-confirm.css")
        self.assertRegex(confirm, r"\.ac-pill[^}]*z-index:45")
        cal = src("static/calendar-todos.css")
        self.assertIn(".cal-todo-dialog-head>div:first-child{flex:1;min-width:0}", cal)
        self.assertIn(".cal-todo-dialog-close{margin-left:auto}", cal)
        mm = src("packs/mindmap/static/mindmap.css")
        self.assertRegex(mm, r"\.mm-zoom\{[^}]*right:12px;bottom:12px")
        self.assertRegex(mm, r"\.mm-zoom\{[^}]*right:7px;bottom:7px")

    def test_l9_board_note_clears_desktop_player(self):
        # 2026-12-03 L9 残留：桌面给页面底部留出播放器高度，提示靠右且限宽，避开左下角的播放器（有壁纸时 .wb-sub-pill 是居中 table，也要覆盖）
        mm = src("packs/mindmap/static/mindmap.css")
        self.assertIn(".mm-page{padding-bottom:var(--mm-player-safe,96px)}", mm)
        self.assertIn(".mm-board-note{text-align:right}", mm)
        self.assertRegex(mm, r"body\.has-bg \.mm-board-note \.wb-sub-pill\{[^}]*margin-left:auto;margin-right:0")

    def test_l5_jitter_and_l6_chat_kicked(self):
        wbc = src("static/wb-common.js")
        self.assertIn("retry(5000 + Math.floor(Math.random() * 5000))", wbc)
        chat = src("chat.html")
        self.assertIn("es.addEventListener('kicked'", chat)
        self.assertIn("function kickedPoll()", chat)
        self.assertIn("function resumeSse()", chat)

if __name__ == "__main__":
    unittest.main()
