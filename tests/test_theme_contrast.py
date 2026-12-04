"""主题配色回归（2026-12-03，起因：聊天页确认卡片 .wcard 用了本页没定义的 var(--panel,#fff)，暗色 / 壁纸下白底浅字）。

python3 -m unittest -v tests.test_theme_contrast
- 静态：每个页面用到的 CSS 变量都要在「这个页面实际加载的样式」里有定义（chat.html、指挥中心各自定义一套；
  工作台页面 = UI_CSS + 外壳 + static/*.css + 包的 css）；带兜底值的 var(--x,#fff) 也算，兜底值会让暗色下露白底。
- 静态：背景用品牌色、文字写死 #fff 的规则，暗色下品牌色是亮青色，必须有 [data-theme=dark] 覆盖把字换成深色。
- 浏览器（Playwright + /usr/bin/chromium，没有就跳过）：亮色 / 暗色 / 暗色 + 壁纸（模拟一张偏亮的壁纸）三种主题，
  打开首页、聊天（含「Agent 想要你确认」卡片）、插件页、随手记、首页确认弹窗；把所有文字隐藏后截图取每段文字背后的真实像素
  （透明卡片、毛玻璃、壁纸都算进去），和文字颜色算对比度。暗色两种主题要求 ≥ 3；亮色要求 ≥ 2.3
  （亮色的 --faint #94a3b8 是设计上的弱提示色，白底约 2.5，不在本次范围）。截图写到 TC_SHOTS（默认 /tmp/theme-contrast-shots）。
- 手机宽度（2026-12-04）：390×844、deviceScaleFactor 3、移动端 UA + 触屏，同样三种主题，加测首页、底栏「更多」抽屉、
  快传剪贴板（「清空未置顶」红字）、随手记管理（删除红字）、聊天会话。起因：暗色 + 壁纸下 #dc2626 红字只有约 2.5:1；
  暗色输入框占位符是浏览器默认灰 #757575（约 3.4–3.8:1）。
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import base64
import os
import re
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

_STATE = tempfile.mkdtemp(prefix="wb-theme-contrast-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import chat as chat_mod, views_assets, views_shell  # noqa: E402
from wbcore.plugins import capabilities as caps, packs as ext  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

ROOT = REPO_ROOT
SHOTS = os.environ.get("TC_SHOTS", "/tmp/theme-contrast-shots")

VAR_USE = re.compile(r"var\(\s*(--[\w-]+)\s*(,[^)]*)?\)")
VAR_DEF = re.compile(r"(?<![\w-])(--[a-zA-Z][\w-]*)\s*:")


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _defs(text):
    return set(VAR_DEF.findall(text))


def _uses(text):
    return [(m.group(1), m.group(0)) for m in VAR_USE.finditer(text)]


class StaticVarTest(unittest.TestCase):
    def test_chat_page_uses_only_its_own_variables(self):
        src = _read("chat.html")
        defined = _defs(src)
        bad = sorted({u for name, u in _uses(src) if name not in defined})
        self.assertEqual(bad, [], "chat.html 用了本页没定义的变量（工作台的 --panel/--text 在这里没有）")

    def test_command_center_uses_only_its_own_variables(self):
        src = _read("command-center/index.html")
        defined = _defs(src)
        bad = sorted({u for name, u in _uses(src) if name not in defined})
        self.assertEqual(bad, [], bad)

    def test_workbench_styles_use_defined_variables(self):
        ui = re.search(r'UI_CSS = r"""(.*?)"""', _read("webui.py"), re.S).group(1)
        base = _defs(ui) | _defs(_read("wbcore/views_shell.py"))
        files = sorted(str(p.relative_to(ROOT)) for p in (ROOT / "static").glob("*.css") if p.name != "APlayer.min.css")
        files += sorted(str(p.relative_to(ROOT)) for p in (ROOT / "packs").glob("*/static/*.css"))
        js_set = _defs(_read("static/wbp-player.js")) | set(re.findall(r"setProperty\(\s*['\"](--[\w-]+)", _read("static/wbp-player.js")))
        allow = {"--mm-player-safe", "--wbp-lib-cut", "--wbp-lib-shift", "--wbp-lib-flip"}   # 故意只给兜底值、由页面按需设置
        bad = []
        for rel in files:
            src = _read(rel)
            defined = base | _defs(src) | js_set | allow
            bad += ["%s: %s" % (rel, u) for name, u in _uses(src) if name not in defined]
        self.assertEqual(sorted(set(bad)), [])

    def test_dark_placeholder_follows_theme(self):
        """暗色下占位符不能用浏览器默认灰 #757575（深色输入框上约 3.4–3.8:1）。"""
        ui = re.search(r'UI_CSS = r"""(.*?)"""', _read("webui.py"), re.S).group(1)
        self.assertRegex(ui, r"\[data-theme=dark\] ::placeholder\{color:var\(--muted\)")
        self.assertRegex(_read("chat.html"), r"\[data-theme=dark\] ::placeholder\{color:var\(--mute\)")

    def test_ac_pill_hidden_under_mobile_more_sheet(self):
        """手机「更多」抽屉（body.nav-sheet，z-index 40）打开时，「N 条等你确认」小标（z-index 45）要先收起，不能压在抽屉上。"""
        self.assertIn("body.nav-sheet .ac-pill{display:none}", _read("static/agent-confirm.css"))

    def test_dark_danger_text_is_light_red(self):
        """快传 / 随手记的危险按钮红字：暗色用 #f87171，暗色 + 壁纸用 #fca5a5；实心红按钮仍是 #dc2626 底白字。"""
        for rel, pre in (("packs/files/static/files.css", "fq"), ("packs/notes/static/notes.css", "nb")):
            css = _read(rel)
            self.assertIn("[data-theme=dark] .%s{--%s-danger:#f87171}" % (pre, pre), css, rel)
            self.assertIn("[data-theme=dark] body.has-bg .%s{--%s-danger:#fca5a5}" % (pre, pre), css, rel)
            self.assertIn("[data-theme=dark] .%s-btn.danger-solid{background:#dc2626" % pre, css, rel)
        from packs.files import views as fv
        from packs.notes import views as nv
        self.assertEqual(fv.ASSET_VER, "20261204mc1")
        self.assertEqual(nv.ASSET_VER, "20261204mc1")

    def test_white_text_on_brand_has_dark_override(self):
        """暗色主题里 --brand 是亮青色 #2dd4bf，白字只有 1.9:1。"""
        brand = re.compile(r"background(?:-color)?:var\(--(?:brand|m-brand|mm-brand|nb-acc|fq-brand)\b")
        white = re.compile(r"(?<![-\w])color:(?:#fff|#ffffff|white)\b")
        srcs = {"webui.py": re.search(r'UI_CSS = r"""(.*?)"""', _read("webui.py"), re.S).group(1)}
        for p in list((ROOT / "static").glob("*.css")) + list((ROOT / "packs").glob("*/static/*.css")):
            srcs[str(p.relative_to(ROOT))] = p.read_text(encoding="utf-8")
        missing = []
        for rel, css in srcs.items():
            rules = re.findall(r"([^{}]+)\{([^{}]*)\}", css)
            dark = set()
            for sel, body in rules:
                if "[data-theme=dark]" in sel and re.search(r"(?<![-\w])color:", body):
                    for s in sel.split(","):
                        dark.add(re.sub(r"\s+", " ", s.replace("[data-theme=dark]", "")).strip())
            for i, (sel, body) in enumerate(rules):
                if "[data-theme=dark]" in sel or not (brand.search(body) and white.search(body)):
                    continue
                # 后面同一选择器又改成了非白字（如 .cd-close 换成普通按钮）也算
                later = set()
                for sel2, body2 in rules[i + 1:]:
                    if "[data-theme=dark]" not in sel2 and re.search(r"(?<![-\w])color:", body2) and not white.search(body2):
                        later |= set(re.sub(r"\s+", " ", x).strip() for x in sel2.split(","))
                for s in sel.split(","):
                    s = re.sub(r"\s+", " ", s).strip()
                    if s and s not in dark and s not in later:
                        missing.append("%s: %s" % (rel, s))
        self.assertEqual(missing, [], "品牌色底 + 白字缺暗色覆盖")


# ====================================================================== 浏览器
WALL = "#e9dfc8"   # 偏亮的壁纸（雪景 / 天空 / 沙滩），暗色主题下最容易看不清


def _wall_url():
    svg = "<svg xmlns='http://www.w3.org/2000/svg' width='16' height='16'><rect width='16' height='16' fill='%s'/></svg>" % WALL
    return "data:image/svg+xml," + svg.replace("#", "%23").replace("<", "%3C").replace(">", "%3E").replace("'", "%27")


COLLECT_JS = r"""() => {
  function rgb(s){var m=/rgba?\(([^)]+)\)/.exec(s||'');if(!m)return null;var p=m[1].split(/[ ,\/]+/).filter(Boolean).map(parseFloat);return [p[0],p[1],p[2],p.length>3?p[3]:1];}
  function path(e){var a=[];while(e&&e.nodeType===1&&a.length<4){var s=e.tagName.toLowerCase();if(e.id){a.unshift(s+'#'+e.id);break;}
    if(typeof e.className==='string'&&e.className.trim())s+='.'+e.className.trim().split(/\s+/).slice(0,2).join('.');a.unshift(s);e=e.parentElement;}return a.join('>');}
  function op(e){var o=1;while(e&&e.nodeType===1){o*=parseFloat(getComputedStyle(e).opacity||1);e=e.parentElement;}return o;}
  function dis(e){while(e&&e.nodeType===1){if(e.disabled||e.getAttribute('aria-disabled')==='true')return true;e=e.parentElement;}return false;}
  var out=[],W=innerWidth,H=innerHeight,all=document.querySelectorAll('body *');
  for(var i=0;i<all.length;i++){var e=all[i],tg=e.tagName,kind,txt;
    if(/^(SCRIPT|STYLE|NOSCRIPT|SVG|PATH|OPTION|OPTGROUP|IFRAME|TEMPLATE)$/i.test(tg))continue;
    if(e.closest('.aplayer-lrc,.wbp-lyric-color-control'))continue;   // 歌词：白字 + 深色描边阴影，用户可调色，有意为之
    if(tg==='INPUT'||tg==='TEXTAREA'){if(/^(checkbox|radio|range|color|file|hidden|submit|button|image)$/i.test(e.type||''))continue;
      if(e.value){kind='value';txt=e.value;}else if(e.placeholder){kind='placeholder';txt=e.placeholder;}else continue;}
    else if(tg==='SELECT'){kind='value';txt=(e.options[e.selectedIndex]||{}).text||'';if(!txt)continue;}
    else{txt='';for(var j=0;j<e.childNodes.length;j++){if(e.childNodes[j].nodeType===3)txt+=e.childNodes[j].textContent;}txt=txt.trim();
      if(!txt||!/[\w\u4e00-\u9fff]/.test(txt))continue;kind='text';}
    var cd=e.closest('details:not([open])');if(cd&&!(e.closest('summary')&&e.closest('summary').parentElement===cd))continue;
    var st=getComputedStyle(e);if(st.visibility!=='visible'||st.display==='none')continue;
    var r;if(kind==='text'){var rg=document.createRange(),L=1e9,T=1e9,R=-1e9,B=-1e9,n=0;
      for(var j=0;j<e.childNodes.length;j++){var c=e.childNodes[j];if(c.nodeType===3&&c.textContent.trim()){rg.selectNodeContents(c);var b=rg.getBoundingClientRect();
        if(b.width&&b.height){n++;L=Math.min(L,b.left);T=Math.min(T,b.top);R=Math.max(R,b.right);B=Math.max(B,b.bottom);}}}
      if(!n)continue;r=[L,T,R,B];}
    else{var b=e.getBoundingClientRect();r=[b.left+4,b.top+3,b.right-4,b.bottom-3];}
    r=[Math.max(0,r[0]),Math.max(0,r[1]),Math.min(W,r[2]),Math.min(H,r[3])];
    if(r[2]-r[0]<3||r[3]-r[1]<3)continue;
    var hit=document.elementFromPoint((r[0]+r[2])/2,(r[1]+r[3])/2);if(!hit||(hit!==e&&!e.contains(hit)))continue;
    var col=kind==='placeholder'?getComputedStyle(e,'::placeholder').color:st.color;
    out.push({path:path(e),txt:txt.slice(0,24),fg:rgb(col),op:op(e),dis:dis(e),r:r});}
  return out;}"""

_X = ":not(#__x1):not(#__x2):not(#__x3):not(#__x4)"
HIDE_CSS = ("*%s,*%s::before,*%s::after{color:transparent!important;-webkit-text-fill-color:transparent!important;"
            "text-shadow:none!important;caret-color:transparent!important;transition:none!important;"
            "text-decoration-color:transparent!important}*%s::placeholder{color:transparent!important}" % (_X, _X, _X, _X))

# 在空白页里把截图画进 canvas，按矩形取每个通道的中位数（不依赖 PIL）
MEDIAN_JS = r"""async (a) => {
  var img=new Image();img.src='data:image/png;base64,'+a.png;await img.decode();
  var c=document.createElement('canvas');c.width=img.width;c.height=img.height;var g=c.getContext('2d');g.drawImage(img,0,0);
  var sx=img.width/a.w;
  return a.rects.map(function(r){var x0=Math.round(r[0]*sx),y0=Math.round(r[1]*sx),x1=Math.min(img.width,Math.round(r[2]*sx)),y1=Math.min(img.height,Math.round(r[3]*sx));
    if(x1-x0<2||y1-y0<2)return null;var d=g.getImageData(x0,y0,x1-x0,y1-y0).data,n=d.length/4,step=Math.max(1,Math.floor(n/3000)),ch=[[],[],[]];
    for(var i=0;i<n;i+=step){ch[0].push(d[i*4]);ch[1].push(d[i*4+1]);ch[2].push(d[i*4+2]);}
    return ch.map(function(v){v.sort(function(p,q){return p-q;});return v[v.length>>1];});});}"""


def _lum(c):
    def f(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c[0]) + 0.7152 * f(c[1]) + 0.0722 * f(c[2])


def _ratio(a, b):
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
             "Version/17.5 Mobile/15E148 Safari/604.1")
THEMES = {"light": ("light", "1", 2.3), "dark": ("dark", "1", 3.0), "darkwall": ("dark", "0", 3.0)}


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BrowserContrastTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._bing = (views_shell.get_bing_list, views_assets.get_bing_list)
        fake = lambda: [{"url": _wall_url(), "title": "test", "copyright": "test"}]   # noqa: E731
        views_shell.get_bing_list = fake
        views_assets.get_bing_list = fake
        app.AUTH["is_default"] = False
        cls.token = "theme-contrast-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port
        ext.set_enabled("notes", True)
        ext.set_enabled("files", True)
        aid = chat_mod.CHAT_AGENTS[0][0]
        caps.register("demo.send", lambda args, ctx: {"ok": True}, caps.CORE, mode="write",
                      schema={"text": {"type": "string", "max": 200, "desc": "内容"}}, desc="给客户发报价邮件",
                      label="配色测试", undo=lambda e, c: {"ok": True}, ask="send")
        code, _ = caps.call("agent:" + aid, "demo.send", {"text": "张三您好，附件是 12 月报价单。"}, {"conv": aid})
        assert code == 202, code
        caps.call("agent:" + aid, "notes.create", {"title": "客户拜访纪要", "body": "聊了年底备货。"}, {"conv": aid}, confirmed=True)
        caps.call("agent:" + aid, "clip.push", {"text": "样品 A 报价 7820 元"}, {"conv": aid}, confirmed=True)
        os.makedirs(SHOTS, exist_ok=True)
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        views_shell.get_bing_list, views_assets.get_bing_list = cls._bing

    def open(self, theme, mode, keep_popup=False, mobile=False):
        th, bgoff, _ = THEMES[theme]
        if mobile:
            ctx = self.br.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=3, is_mobile=True,
                                      has_touch=True, user_agent=UA_MOBILE)
        else:
            ctx = self.br.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(ctx.close)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s');localStorage.setItem('wb_bg_off','%s');"
                            "localStorage.setItem('wb_bg_every','0');}catch(e){}" % (th, bgoff))
        pg = ctx.new_page()
        pg.goto(self.base + "/?" + mode, wait_until="load")
        pg.wait_for_selector("#wbPlayerFrame")
        fr = None
        for _ in range(100):
            fr = next((f for f in pg.frames if f != pg.main_frame and mode.split("&")[0] in f.url), None)
            if fr:
                break
            pg.wait_for_timeout(100)
        self.assertIsNotNone(fr)
        fr.wait_for_load_state("load")
        fr.wait_for_function("() => !!window.WBAgentConfirm")
        pg.wait_for_timeout(1200)
        if not keep_popup and fr.evaluate("() => { var m = document.getElementById('acModal'); return !!(m && m.classList.contains('open')); }"):
            fr.click("#acLater")
            pg.wait_for_timeout(500)
        return pg, fr

    def frames(self, pg):
        """[(frame, 内容区左上角在主视口里的坐标)]。Playwright 的 bounding_box 已是相对主视口的坐标。"""
        out = []
        for fr in pg.frames:
            if fr.parent_frame is None:
                out.append((fr, 0.0, 0.0))
                continue
            try:
                el = fr.frame_element()
                bb = el.bounding_box()
                pad = el.evaluate("e => { var s = getComputedStyle(e); return [parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft),"
                                  " parseFloat(s.borderTopWidth) + parseFloat(s.paddingTop)]; }")
            except Exception:
                continue
            if bb:
                out.append((fr, bb["x"] + pad[0], bb["y"] + pad[1]))
        return out

    def low(self, pg, theme, tag, focus=None):
        need = THEMES[theme][2]
        fws = self.frames(pg)
        offs = dict((id(f), (x, y)) for f, x, y in fws)
        items = []
        for fr, ox, oy in fws:
            for it in fr.evaluate(COLLECT_JS):
                ax, ay = (it["r"][0] + it["r"][2]) / 2 + ox, (it["r"][1] + it["r"][3]) / 2 + oy
                # 被上层页面（弹窗遮罩等）盖住的不算：逐级到父页面里看这一点落在不在这个 iframe 上
                f, vis = fr, True
                while vis and f.parent_frame is not None:
                    px, py = offs.get(id(f.parent_frame), (0.0, 0.0))
                    vis = f.frame_element().evaluate(
                        "(el, p) => { var h = el.ownerDocument.elementFromPoint(p[0], p[1]); return !!h && (h === el || el.contains(h)); }",
                        [ax - px, ay - py])
                    f = f.parent_frame
                if vis and it["fg"] and not it["dis"]:
                    it["r"] = [it["r"][0] + ox, it["r"][1] + oy, it["r"][2] + ox, it["r"][3] + oy]
                    items.append(it)
        pg.screenshot(path=os.path.join(SHOTS, "%s-%s.png" % (theme, tag)))
        for fr, _, _ in fws:
            fr.evaluate("(c) => { var s = document.createElement('style'); s.id = '__tcHide'; s.textContent = c;"
                        " (document.head || document.documentElement).appendChild(s); }", HIDE_CSS)
        pg.wait_for_timeout(150)
        png = base64.b64encode(pg.screenshot()).decode()
        for fr, _, _ in fws:
            fr.evaluate("() => { var s = document.getElementById('__tcHide'); if (s) s.remove(); }")
        tmp = pg.context.new_page()
        bgs = tmp.evaluate(MEDIAN_JS, {"png": png, "w": pg.viewport_size["width"], "rects": [i["r"] for i in items]})
        tmp.close()
        bad = []
        for it, bg in zip(items, bgs):
            if not bg:
                continue
            a = it["fg"][3] * it["op"]
            fg = [it["fg"][k] * a + bg[k] * (1 - a) for k in range(3)]
            cr = _ratio(fg, bg)
            if cr < need or (focus and THEMES[theme][0] == "dark" and focus[0] in it["path"] and cr < focus[1]):
                bad.append("%.2f %s「%s」" % (cr, it["path"], it["txt"]))
        return len(items), bad

    def check(self, theme, tag, pg, min_n=5, focus=None):
        n, bad = self.low(pg, theme, tag, focus)
        self.assertGreater(n, min_n, "没取到文字（%s %s）" % (theme, tag))
        self.assertEqual(bad, [], "%s %s 对比度不够" % (theme, tag))

    def _each_theme(self, tag, mode, prep=None, keep_popup=False, mobile=False, min_n=5, focus=None):
        for theme in THEMES:
            with self.subTest(theme=theme):
                pg, fr = self.open(theme, mode, keep_popup, mobile)
                if prep:
                    prep(pg, fr)
                self.check(theme, tag, pg, min_n, focus)

    def test_home(self):
        self._each_theme("home", "mode=home")

    def test_home_confirm_popup(self):
        def prep(pg, fr):
            if not fr.evaluate("() => document.getElementById('acModal').classList.contains('open')"):
                fr.click("#acPill")
            fr.wait_for_selector("#acModal.open")
            pg.wait_for_timeout(900)
        self._each_theme("confirm", "mode=home", prep, keep_popup=True)

    def test_chat_confirm_card(self):
        def prep(pg, fr):
            cf = None
            for _ in range(80):
                cf = next((f for f in pg.frames if f.url.endswith("/chat")), None)
                if cf:
                    break
                pg.wait_for_timeout(100)
            cf.wait_for_selector(".wcard", timeout=10000)
            pg.wait_for_timeout(600)
            self.assertIn("Agent 想要你确认", cf.inner_text(".wcard"))
        self._each_theme("chat", "mode=agent", prep)

    def test_plugins(self):
        self._each_theme("plugins", "mode=plugins")

    def test_notes(self):
        self._each_theme("notes", "mode=notes")

    # ---------------------------------------------------------------- 手机宽度（390×844）
    @staticmethod
    def _close_confirm(pg, fr):
        """「Agent 想要你确认」弹窗可能晚一点才弹出来，盖住要查的按钮。"""
        pg.wait_for_timeout(800)
        if fr.evaluate("() => { var m = document.getElementById('acModal'); return !!(m && m.classList.contains('open')); }"):
            fr.click("#acLater")
            pg.wait_for_timeout(500)

    def test_mobile_home(self):
        def prep(pg, fr):
            self.assertTrue(fr.evaluate("() => getComputedStyle(document.querySelector('nav.bottombar')).display === 'flex'"))
        self._each_theme("m-home", "mode=home", prep, mobile=True)

    def test_mobile_more_sheet(self):
        def prep(pg, fr):
            fr.click("#moreTab")
            pg.wait_for_timeout(700)
            self.assertTrue(fr.evaluate("() => document.body.classList.contains('nav-sheet')"))
            # 抽屉打开时「N 条等你确认」小标要收起，不能压在抽屉上（2026-12-04）
            self.assertTrue(fr.evaluate("() => { var p = document.getElementById('acPill');"
                                        " return !p || getComputedStyle(p).display === 'none'; }"), "确认小标压在抽屉上")
        # 测试环境只启用了少数插件，抽屉里条目少（主题 / 背景等按钮的文字是 ::after，不计；确认小标此时收起）
        self._each_theme("m-more", "mode=home", prep, mobile=True, min_n=1)

    def test_mobile_files_clip(self):
        def prep(pg, fr):
            self._close_confirm(pg, fr)
            fr.get_by_text("剪贴板", exact=True).first.click()   # 切子页会换 iframe 里的页面
            pg.wait_for_timeout(1500)
            fr = next(f for f in pg.frames if f != pg.main_frame and "mode=files" in f.url)
            fr.wait_for_selector("#fqClipClear", state="visible")
            self._close_confirm(pg, fr)
            self.assertTrue(fr.evaluate("() => { var b = document.getElementById('fqClipClear').getBoundingClientRect();"
                                        " var h = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);"
                                        " return !!h && h.closest('#fqClipClear') !== null; }"), "「清空未置顶」被挡住了")
        # 危险红字：修前暗色 + 壁纸约 1.7–2.5:1，修后约 4.3:1，要求 ≥ 4
        self._each_theme("m-files-clip", "mode=files", prep, mobile=True, focus=("fqClipClear", 4.0))

    def test_mobile_notes_manage(self):
        def prep(pg, fr):
            self._close_confirm(pg, fr)
            fr.get_by_text("管理", exact=True).first.click()
            fr.wait_for_selector(".nb-mg-a .nb-btn.danger", state="visible")
            pg.wait_for_timeout(900)
        # 删除红字：修前暗色约 3.6:1，修后 ≥ 4.5
        self._each_theme("m-notes-manage", "mode=notes", prep, mobile=True, focus=("span.nb-mg-a>button", 4.5))

    def test_mobile_chat_conversation(self):
        def prep(pg, fr):
            cf = None
            for _ in range(80):
                cf = next((f for f in pg.frames if f.url.endswith("/chat")), None)
                if cf:
                    break
                pg.wait_for_timeout(100)
            cf.wait_for_load_state("load")
            pg.wait_for_timeout(600)
            cf.click(".ag:not(.offline)")
            cf.wait_for_selector(".wcard", state="visible", timeout=10000)
            pg.wait_for_timeout(700)
        self._each_theme("m-chat", "mode=agent", prep, mobile=True)


if __name__ == "__main__":
    unittest.main()
