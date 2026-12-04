"""Agent 聊天「引用回复」（2026-12-04）。

python3 -m unittest -v tests.test_chat_reply
- 后端：/api/chat/send、/api/chat/upload 带 reply_to 时存 reply_to + quote{from, text≤120}；摘要规则（卡片标题、[图片]、
  [文件] 文件名、去【工作台】）；reply_to 不是正整数 → 400 bad_reply_to，本会话里没有这条 → 400 reply_gone 且什么也不存；
  群聊路由（to）照旧；/api/agent/next 下发的 new 带 reply_to / quote，正文前多一行「（回复 #id 发送者：「摘要」）」，存储原文不变；
  Agent 交回时可选 reply_to。
- 浏览器（Playwright + /usr/bin/chromium，没有就跳过）：点气泡弹「复制 / 回复」消息操作卡片（Agent 在右、我的在左、不出屏）、
  点回复出引用条、Esc 取消、发送后气泡有引用块、点引用块跳到原消息并高亮、原消息删了显示「原消息已删除」；
  复制 toast「已复制」+ 剪贴板 API 不可用时 execCommand 兜底；右键也弹并拦系统菜单；卡片里 ↑↓ / 回车；滚动、点外面、切会话关；
  图片放大、链接、卡片按钮、系统消息、选中文字、管理记录勾选这些原有点击不受影响；重渲染后只绑一次；手机轻点不弹、长按弹、
  松手不误点、挪动取消、管理模式不弹。设 REPLY_SHOTS=1 时另存 /tmp/menu-dark.png、/tmp/menu-light.png。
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
import shutil
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-chat-reply-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
import agentq  # noqa: E402
from wbcore import chat as chat_mod  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

agentq.MERGE = 0   # 连发合并等 5 秒：测试里不等
AID = chat_mod.CHAT_AGENTS[0][0]
AID2 = chat_mod.CHAT_AGENTS[1][0]
PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class _Srv:
    token = "chat-reply-test-session"

    @classmethod
    def start(cls):
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port

    @classmethod
    def stop(cls):
        cls.server.shutdown()
        cls.server.server_close()


def req(method, path, body=None, cookie=True, xwb=True, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", _Srv.server.server_port, timeout=20)
    h = {}
    if cookie:
        h["Cookie"] = "wb_sess=" + _Srv.token
    if xwb:
        h["X-WB"] = "1"
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    raw = r.read().decode("utf-8", "replace")
    conn.close()
    try:
        return r.status, json.loads(raw)
    except ValueError:
        return r.status, raw


def setUpModule():
    _Srv.start()


def tearDownModule():
    _Srv.stop()


def _reset(conv):
    chat_mod.chat_delete_msgs(conv, None)


def _msg(conv, mid):
    return chat_mod.chat_find(conv, mid)


class BackendTest(unittest.TestCase):
    def setUp(self):
        _reset(AID)
        _reset(AID2)

    def test_send_stores_reply_to_and_quote(self):
        a = chat_mod.chat_append(AID, AID, "  明天上午\n十点   开会，记得带报价单  ")
        code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "好的收到", "reply_to": a})
        self.assertEqual(code, 200, r)
        m = _msg(AID, r["id"])
        self.assertEqual(m["text"], "好的收到")
        self.assertEqual(m["reply_to"], a)
        self.assertEqual(m["quote"], {"from": AID, "text": "明天上午 十点 开会，记得带报价单"})

    def test_quote_summaries(self):
        img = chat_mod.chat_append(AID, "user", "看这张", image="/api/chat/file/" + "a" * 32 + ".png")
        fil = chat_mod.chat_append(AID, AID, "", file={"url": "/api/chat/file/" + "b" * 32 + ".pdf", "name": "报价 12月.pdf", "size": 3})
        card = chat_mod.chat_append(AID, "工作台", "【工作台】Agent 想发邮件", meta={"card": {"kind": "confirm", "title": "确认：给张三发报价", "buttons": []}})
        sysm = chat_mod.chat_append(AID, "工作台", "【工作台】muse 已上线")
        long = chat_mod.chat_append(AID, AID, "长" * 300)
        want = {img: "[图片] 看这张", fil: "[文件] 报价 12月.pdf", card: "确认：给张三发报价", sysm: "muse 已上线"}
        for mid, txt in want.items():
            code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "回 %d" % mid, "reply_to": mid})
            self.assertEqual(code, 200, r)
            self.assertEqual(_msg(AID, r["id"])["quote"]["text"], txt)
        code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "回长的", "reply_to": long})
        q = _msg(AID, r["id"])["quote"]["text"]
        self.assertEqual(len(q), 120)
        self.assertTrue(q.endswith("…"))

    def test_bad_reply_to_is_400_and_stores_nothing(self):
        a = chat_mod.chat_append(AID, AID, "hi")
        other = chat_mod.chat_append(AID2, AID2, "别的会话")
        n0 = len(chat_mod.chat_load(AID))
        for bad in ("abc", "1", True, -1, 1.5, [1], {"id": 1}):
            code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "x", "reply_to": bad})
            self.assertEqual(code, 400, (bad, r))
            self.assertEqual(r.get("code"), "bad_reply_to", bad)
        for gone in (a + 999, other + 50):
            code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "x", "reply_to": gone})
            self.assertEqual(code, 400, r)
            self.assertEqual(r.get("code"), "reply_gone")
        self.assertEqual(len(chat_mod.chat_load(AID)), n0)
        # 0 / null / 没给 = 普通消息
        for ok in (0, None):
            code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "普通", "reply_to": ok})
            self.assertEqual(code, 200, r)
            self.assertNotIn("quote", _msg(AID, r["id"]))
            self.assertNotIn("reply_to", _msg(AID, r["id"]))

    def test_still_needs_xwb_and_same_origin(self):
        a = chat_mod.chat_append(AID, AID, "hi")
        code, _ = req("POST", "/api/chat/send", {"agent": AID, "text": "x", "reply_to": a},
                      headers={"Origin": "https://evil.example"})
        self.assertEqual(code, 403)
        code, _ = req("POST", "/api/chat/send", {"agent": AID, "text": "x", "reply_to": a}, cookie=False)
        self.assertEqual(code, 401)

    def test_upload_with_reply_to(self):
        a = chat_mod.chat_append(AID, AID, "发我截图")
        code, r = req("POST", "/api/chat/upload", {"agent": AID, "filename": "s.png", "mime": "image/png", "data": PNG,
                                                   "text": "这个", "route": "这个", "reply_to": a})
        self.assertEqual(code, 200, r)
        m = _msg(AID, r["id"])
        self.assertEqual(m["reply_to"], a)
        self.assertEqual(m["quote"]["text"], "发我截图")
        self.assertTrue(m["image"].startswith("/api/chat/file/"))
        up = os.path.join(chat_mod.CHAT_DIR, "uploads")
        before = set(os.listdir(up))
        code, r = req("POST", "/api/chat/upload", {"agent": AID, "filename": "s.png", "mime": "image/png", "data": PNG,
                                                   "reply_to": a + 500})
        self.assertEqual(code, 400, r)
        self.assertEqual(r.get("code"), "reply_gone")
        self.assertEqual(set(os.listdir(up)), before, "引用不对时不该留下文件")

    def test_group_routing_unchanged(self):
        code, r = req("POST", "/api/chat/group/save", {"id": "", "name": "引用测试群", "members": [AID, AID2], "lead": "", "hop_max": 3},
                      headers={"Origin": _Srv.base})
        self.assertEqual(code, 200, r)
        gid = r["group"]["id"]
        a = chat_mod.chat_append(gid, AID, "我做完了", meta={"to": [], "hop": 1})
        name2 = chat_mod.agent_name(AID2)
        code, r = req("POST", "/api/chat/send", {"agent": gid, "text": "@%s 你看下这个" % name2, "reply_to": a})
        self.assertEqual(code, 200, r)
        m = _msg(gid, r["id"])
        self.assertEqual(m["to"], [AID2])
        self.assertEqual(m["reply_to"], a)
        self.assertEqual(m["quote"]["from"], AID)

    def test_agent_next_carries_quote_line_and_store_unchanged(self):
        tok = chat_mod.agent_tokens()[AID]
        bearer = {"Authorization": "Bearer " + tok, "X-Agent-Id": "inst-reply-1"}
        # 先把之前的都消化掉
        a = chat_mod.chat_append(AID, AID, "报价单我放在共享盘了，文件名是 12 月报价")
        chat_mod.chat_append(AID, "user", "旧的")
        code, r = req("GET", "/api/agent/next?wait=0", cookie=False, xwb=False, headers=bearer)
        if r.get("task"):
            req("POST", "/api/agent/task/" + r["task"]["id"], {"reply": ""}, cookie=False, xwb=False, headers=bearer)
        code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "在哪个目录？", "reply_to": a})
        self.assertEqual(code, 200, r)
        uid = r["id"]
        task = None
        for _ in range(20):
            code, r = req("GET", "/api/agent/next?wait=1", cookie=False, xwb=False, headers=bearer)
            self.assertEqual(code, 200, r)
            task = r.get("task")
            if task:
                break
        self.assertIsNotNone(task)
        nm = [m for m in task["new"] if m["id"] == uid][0]
        self.assertEqual(nm["reply_to"], a)
        self.assertEqual(nm["quote"]["from"], AID)
        self.assertTrue(nm["text"].startswith("（回复 #%d %s：「报价单我放在共享盘了，文件名是 12 月报价」）\n在哪个目录？" % (a, chat_mod.agent_name(AID))), nm["text"])
        self.assertEqual(_msg(AID, uid)["text"], "在哪个目录？", "存储里的原文不能改")
        # Agent 交回带 reply_to → 它的回复也带引用；格式不对的 reply_to 忽略、不拦回复
        code, r = req("POST", "/api/agent/task/" + task["id"], {"reply": "在 /共享/报价/2026-12", "reply_to": uid},
                      cookie=False, xwb=False, headers=bearer)
        self.assertEqual(code, 200, r)
        rm = _msg(AID, r["id"])
        self.assertEqual(rm["reply_to"], uid)
        self.assertEqual(rm["quote"], {"from": "user", "text": "在哪个目录？"})
        code, r = req("POST", "/api/chat/send", {"agent": AID, "text": "谢谢"})
        for _ in range(20):
            code, r2 = req("GET", "/api/agent/next?wait=1", cookie=False, xwb=False, headers=bearer)
            if r2.get("task"):
                break
        t2 = r2["task"]
        self.assertEqual(t2["new"][-1]["text"], "谢谢")
        # 上下文里引用过的消息同样带引用行
        ctx = [m for m in t2["context"] if m["id"] == uid]
        self.assertTrue(ctx and ctx[0]["text"].startswith("（回复 #%d" % a))
        code, r = req("POST", "/api/agent/task/" + t2["id"], {"reply": "不客气", "reply_to": "zz"}, cookie=False, xwb=False, headers=bearer)
        self.assertEqual(code, 200, r)
        self.assertNotIn("quote", _msg(AID, r["id"]))


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()

    def setUp(self):
        _reset(AID)
        _reset(AID2)
        self.m1 = chat_mod.chat_append(AID, "user", "帮我看下 12 月的报价单，客户催了")
        self.m2 = chat_mod.chat_append(AID, AID, "好的。12 月报价单已整理：样品 A 7820 元，样品 B 8150 元，"
                                                "含税含运费，有效期到月底。需要我直接发给张三吗？<b>不要转义我</b>")
        for i in range(12):
            chat_mod.chat_append(AID, "user" if i % 2 else AID, "填充消息 %d，让列表能滚动起来。" % i)
        chat_mod.chat_append(AID2, AID2, "另一个会话")

    def page(self, theme="light", mobile=False):
        if mobile:
            ctx = self.br.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, device_scale_factor=2)
        else:
            ctx = self.br.new_context(viewport={"width": 1280, "height": 860})
        self.addCleanup(ctx.close)
        ctx.add_cookies([{"name": "wb_sess", "value": _Srv.token, "domain": "127.0.0.1", "path": "/"}])
        ctx.add_init_script("try{localStorage.setItem('wbp_theme','%s');localStorage.setItem('chat.agent','%s');}catch(e){}" % (theme, AID))
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errs, []))
        pg.goto(_Srv.base + "/chat", wait_until="load")
        if mobile:
            pg.wait_for_selector('.ag[data-id="%s"]' % AID)
            pg.click('.ag[data-id="%s"]' % AID)
        pg.wait_for_selector('.row[data-id="%d"]' % self.m2)
        return pg

    # ---- 小工具 ----
    def menu_on(self, pg):
        return pg.evaluate("() => document.getElementById('rpmenu').classList.contains('on')")

    def open_menu(self, pg, sel):
        pg.locator(sel).click()
        pg.wait_for_selector("#rpmenu.on")
        # 等弹出动画（缩放）跑完再量位置大小
        pg.wait_for_function("() => document.getElementById('rpmenu').getAnimations().every(a => a.playState !== 'running')")

    def long_press(self, pg, sel, hold=700, end=True):
        pg.evaluate("""([sel, end]) => { const el = document.querySelector(sel); const r = el.getBoundingClientRect();
            const t = new Touch({identifier: 1, target: el, clientX: r.left + 10, clientY: r.top + 10});
            el.dispatchEvent(new TouchEvent('touchstart', {touches: [t], targetTouches: [t], changedTouches: [t], bubbles: true, cancelable: true}));
            window.__lpEnd = () => { const ev = new TouchEvent('touchend', {touches: [], targetTouches: [], changedTouches: [t], bubbles: true, cancelable: true});
              el.dispatchEvent(ev); return ev.defaultPrevented; }; }""", [sel, end])
        pg.wait_for_timeout(hold)

    def test_click_bubble_menu_reply_send_and_jump(self):
        pg = self.page()
        self.assertEqual(pg.locator("audio").count(), 0)
        self.assertEqual(pg.locator(".rp").count(), 0, "悬停圆形回复按钮已去掉")
        self.assertEqual(pg.locator("#rpmenu").count(), 1)
        row = pg.locator('.row[data-id="%d"]' % self.m2)
        menu = pg.locator("#rpmenu")
        self.assertFalse(menu.is_visible())
        row.locator(".bub").hover()
        pg.wait_for_timeout(150)
        self.assertFalse(menu.is_visible(), "悬停不弹")
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        items = menu.locator("button")
        self.assertEqual(items.count(), 2)
        self.assertEqual([items.nth(i).inner_text().strip() for i in range(2)], ["复制", "回复"])
        self.assertEqual(menu.locator("svg").count(), 2)
        # 贴在 Agent 气泡右侧、整张在可视区里
        mb, bb = menu.bounding_box(), row.locator(".bub").bounding_box()
        self.assertGreaterEqual(mb["x"], bb["x"] + bb["width"] - 1, (mb, bb))
        self.assertTrue(170 <= mb["width"] <= 190 and mb["y"] >= 0 and mb["y"] + mb["height"] <= 860 and mb["x"] + mb["width"] <= 1280, mb)
        self.assertTrue(40 <= items.nth(0).bounding_box()["height"] <= 48)
        # 再点同一个气泡 = 关
        row.locator(".bub").click()
        pg.wait_for_timeout(100)
        self.assertFalse(self.menu_on(pg))
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        menu.locator("[data-op=reply]").click()
        self.assertFalse(menu.is_visible())
        bar = pg.locator("#rbar")
        self.assertTrue(bar.is_visible())
        self.assertIn("回复 %s" % chat_mod.agent_name(AID), bar.inner_text())
        self.assertIn("<b>不要转义我</b>", pg.locator("#rbT").inner_text(), "摘要必须转义输出")
        self.assertEqual(pg.locator("#rbT b").count(), 1)
        self.assertEqual(pg.evaluate("document.activeElement.id"), "input", "点回复后焦点回到输入框")
        pg.locator("#input").press("Escape")
        self.assertFalse(bar.is_visible())
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        menu.locator("[data-op=reply]").click()
        pg.fill("#input", "发吧，抄送我")
        pg.locator("#input").press("Enter")
        pg.wait_for_function("() => !document.getElementById('rbar').classList.contains('on')")
        mine = pg.locator(".row.me .qt").last
        mine.wait_for()
        self.assertIn(chat_mod.agent_name(AID), mine.locator("b").inner_text())
        self.assertIn("12 月报价单已整理", mine.inner_text())
        self.assertEqual(pg.locator(".bub b:text('不要转义我')").count(), 0)
        self.assertEqual(chat_mod.chat_load(AID)[-1]["reply_to"], self.m2)
        # 我的消息：卡片在气泡左侧
        me_bub = pg.locator(".row.me .bub").last
        h = me_bub.bounding_box()["height"]
        me_bub.click(position={"x": 10, "y": h - 6})    # 点引用块下面的正文
        pg.wait_for_selector("#rpmenu.on")
        pg.keyboard.press("Escape")
        # 点引用块：跳到原消息并高亮，不弹卡片
        pg.evaluate("document.getElementById('msgs').scrollTop = 1e6")
        mine.click()
        pg.wait_for_selector('.row.hit[data-id="%d"]' % self.m2)
        self.assertFalse(self.menu_on(pg), "点引用块不弹卡片")
        pg.wait_for_timeout(900)
        box = row.bounding_box()
        self.assertTrue(box and 0 <= box["y"] <= 860, box)
        code, r = req("POST", "/api/chat/delete", {"agent": AID, "ids": [self.m2]})
        self.assertEqual(code, 200, r)
        pg.wait_for_function("() => !document.querySelector('.row[data-id=\"%d\"]')" % self.m2)
        self.assertIn("原消息已删除", pg.locator(".row.me .qt").last.inner_text())

    def test_my_message_menu_on_left(self):
        pg = self.page()
        bub = pg.locator('.row[data-id="%d"] .bub' % self.m1)
        bub.evaluate("e => e.scrollIntoView({block:'center'})")
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m1)
        mb, bb = pg.locator("#rpmenu").bounding_box(), bub.bounding_box()
        self.assertLessEqual(mb["x"] + mb["width"], bb["x"] + 1, (mb, bb))

    def test_copy_toast_and_fallback(self):
        pg = self.page()
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=_Srv.base)
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        pg.locator("#rpmenu [data-op=copy]").click()
        pg.wait_for_selector("#ctoast.on")
        self.assertEqual(pg.locator("#ctoast").inner_text(), "已复制")
        self.assertIn("<b>不要转义我</b>", pg.evaluate("navigator.clipboard.readText()"))
        self.assertFalse(pg.locator("#rbar").is_visible(), "复制不进引用")
        # 剪贴板 API 不可用 → textarea + execCommand 兜底
        pg.evaluate("""() => { Object.defineProperty(navigator, 'clipboard', {value: undefined, configurable: true});
            window.__cp = []; const ex = document.execCommand.bind(document);
            document.execCommand = c => { if (c === 'copy') { window.__cp.push(document.activeElement.value); return true } return ex(c) };
            document.getElementById('ctoast').classList.remove('on'); }""")
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m1)
        pg.locator("#rpmenu [data-op=copy]").click()
        pg.wait_for_selector("#ctoast.on")
        self.assertEqual(pg.evaluate("window.__cp"), ["帮我看下 12 月的报价单，客户催了"])
        self.assertEqual(pg.locator("textarea").count(), 1, "兜底用的 textarea 用完要删")

    def test_right_click_and_keyboard(self):
        pg = self.page()
        bub = pg.locator('.row[data-id="%d"] .bub' % self.m2)
        prevented = pg.evaluate("""id => { const el = document.querySelector('.row[data-id="'+id+'"] .bub'); const r = el.getBoundingClientRect();
            const ev = new MouseEvent('contextmenu', {bubbles: true, cancelable: true, button: 2, clientX: r.left + 20, clientY: r.top + 10});
            el.dispatchEvent(ev); return ev.defaultPrevented; }""", self.m2)
        self.assertTrue(prevented, "右键要拦掉系统菜单")
        self.assertTrue(self.menu_on(pg))
        pg.keyboard.press("Escape")
        self.assertFalse(self.menu_on(pg))
        bub.click(button="right")
        pg.wait_for_selector("#rpmenu.on")
        self.assertEqual(pg.evaluate("document.activeElement.dataset.op"), "copy")
        pg.keyboard.press("ArrowDown")
        self.assertEqual(pg.evaluate("document.activeElement.dataset.op"), "reply")
        self.assertTrue(pg.evaluate("document.activeElement.matches(':focus-visible')"), "键盘移动后焦点可见")
        pg.keyboard.press("ArrowDown")
        self.assertEqual(pg.evaluate("document.activeElement.dataset.op"), "copy", "到底回到头")
        pg.keyboard.press("ArrowUp")
        pg.keyboard.press("Enter")
        self.assertFalse(self.menu_on(pg))
        self.assertTrue(pg.locator("#rbar").is_visible())
        # 滚动关闭
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        pg.evaluate("(() => { const b = document.getElementById('msgs'); b.scrollTop = b.scrollTop > 200 ? b.scrollTop - 150 : b.scrollTop + 150 })()")
        pg.wait_for_function("() => !document.getElementById('rpmenu').classList.contains('on')")
        # 点外面关闭
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        pg.locator("#hname").click()
        self.assertFalse(self.menu_on(pg))
        # 切会话关闭
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        pg.click('.ag[data-id="%s"]' % AID2)
        self.assertFalse(self.menu_on(pg))

    def test_existing_clicks_untouched(self):
        img = chat_mod.chat_append(AID, "user", "看图", image="/static/icon-192.png")
        lk = chat_mod.chat_append(AID, AID, "链接 https://example.invalid/x 在这")
        cid = chat_mod.chat_append(AID, "工作台", "【工作台】Agent 想发邮件",
                                   meta={"card": {"kind": "confirm", "title": "确认：给张三发报价", "buttons": [["zz-nope", "不存在的操作", ""]]}})
        sysm = chat_mod.chat_append(AID, "工作台", "【工作台】muse 已上线")
        pg = self.page()
        pg.reload()
        pg.wait_for_selector('.wcard[data-id="%d"]' % cid)
        # 图片：点了放大、不弹卡片
        pg.locator('.row[data-id="%d"] img[data-zoom]' % img).click()
        pg.wait_for_function("() => document.getElementById('zoom').style.display === 'flex'")
        self.assertFalse(self.menu_on(pg))
        pg.locator("#zoom").click()
        pg.wait_for_function("() => document.getElementById('zoom').style.display !== 'flex'", timeout=5000)
        # 纯图片：右键图片弹卡片，「复制」给图片完整地址
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=_Srv.base)
        img2 = chat_mod.chat_append(AID, AID, "", image="/static/icon-192.png")
        pg.reload()
        pg.wait_for_selector('.row[data-id="%d"] img' % img2)
        pg.locator('.row[data-id="%d"] img' % img2).click(button="right")
        pg.wait_for_selector("#rpmenu.on")
        self.assertNotEqual(pg.evaluate("document.getElementById('zoom').style.display"), "flex", "右键不放大")
        pg.locator("#rpmenu [data-op=copy]").click()
        pg.wait_for_selector("#ctoast.on")
        self.assertEqual(pg.evaluate("navigator.clipboard.readText()"), _Srv.base + "/static/icon-192.png")
        # 链接：照常打开、不弹卡片
        with pg.context.expect_page() as pop:
            pg.locator('.row[data-id="%d"] .bub a' % lk).click()
        pop.value.close()
        self.assertFalse(self.menu_on(pg))
        # 卡片按钮：照常发 /api/chat/card、不弹卡片；点卡片正文弹
        with pg.expect_response(lambda r: "/api/chat/card" in r.url):
            pg.locator('.wcard[data-id="%d"] [data-card]' % cid).click()
        pg.wait_for_selector('.wcard[data-id="%d"] .wc-e' % cid)
        self.assertFalse(self.menu_on(pg))
        self.open_menu(pg, '.wcard[data-id="%d"] b' % cid)
        pg.keyboard.press("Escape")
        # 系统消息
        self.open_menu(pg, '.sys[data-id="%d"] span' % sysm)
        pg.locator("#rpmenu [data-op=reply]").click()
        self.assertIn("回复 工作台", pg.locator("#rbar").inner_text())
        pg.locator("#rbX").click()
        # 选中文字：不弹
        b = pg.locator('.row[data-id="%d"] .bub' % self.m2)
        b.evaluate("e => e.scrollIntoView({block:'center'})")
        bb = b.bounding_box()
        pg.mouse.move(bb["x"] + 8, bb["y"] + 10)
        pg.mouse.down()
        pg.mouse.move(bb["x"] + bb["width"] - 10, bb["y"] + 12, steps=8)
        pg.mouse.up()
        self.assertTrue(pg.evaluate("String(getSelection()).length") > 3)
        pg.wait_for_timeout(100)
        self.assertFalse(self.menu_on(pg), "选中文字时不弹")
        pg.evaluate("getSelection().removeAllRanges()")
        # 头像、时间等气泡外的地方不弹
        pg.locator('.row[data-id="%d"] .ava' % self.m2).click()
        self.assertFalse(self.menu_on(pg))
        # 管理记录：点消息是勾选，不弹
        pg.click("#mng")
        pg.locator('.row[data-id="%d"] .bub' % self.m2).click()
        self.assertFalse(self.menu_on(pg))
        self.assertTrue(pg.locator('.row[data-id="%d"] .ck' % self.m2).is_checked())
        self.assertIn("已选 1 条", pg.locator("#selN").inner_text())
        pg.locator('.row[data-id="%d"] .bub' % self.m2).click(button="right")
        self.assertFalse(self.menu_on(pg))
        pg.click("#selX")
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)

    def test_rerender_binds_once(self):
        pg = self.page()
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=_Srv.base)
        for _ in range(3):   # 真实的重渲染：切会话、开关管理记录（都会整段重画消息列表）
            pg.click('.ag[data-id="%s"]' % AID2)
            pg.click('.ag[data-id="%s"]' % AID)
            pg.wait_for_selector('.row[data-id="%d"]' % self.m2)
            pg.click("#mng")
            pg.click("#mng")
        pg.evaluate("""() => { window.__n = 0; const w = navigator.clipboard.writeText.bind(navigator.clipboard);
            navigator.clipboard.writeText = t => { window.__n++; return w(t) }; }""")
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        self.assertEqual(pg.locator("#rpmenu").count(), 1)
        self.assertEqual(pg.locator(".rpmenu").count(), 1)
        pg.locator("#rpmenu [data-op=copy]").click()
        pg.wait_for_selector("#ctoast.on")
        self.assertEqual(pg.evaluate("window.__n"), 1, "重渲染后只执行一次")

    def test_mobile_long_press_menu(self):
        self.img = chat_mod.chat_append(AID, AID, "", image="/static/icon-192.png")
        pg = self.page(mobile=True)
        menu = pg.locator("#rpmenu")
        sel = '.row[data-id="%d"] .bub' % self.m2
        # 轻点不弹
        pg.locator(sel).tap()
        pg.wait_for_timeout(150)
        self.assertFalse(menu.is_visible(), "手机轻点不弹")
        self.long_press(pg, sel)
        self.assertTrue(menu.is_visible(), "长按应出卡片")
        self.assertTrue(pg.evaluate("window.__lpEnd()"), "松手后的 click 要拦掉，不能误点")
        self.assertTrue(menu.is_visible())
        mb = menu.bounding_box()
        self.assertTrue(mb["x"] >= 0 and mb["x"] + mb["width"] <= 390 and mb["y"] >= 0 and mb["y"] + mb["height"] <= 844, mb)
        menu.locator("[data-op=reply]").click()
        self.assertTrue(pg.locator("#rbar").is_visible())
        self.assertFalse(menu.is_visible())
        # 手指挪动超 10px 取消
        pg.evaluate("""sel => { const el = document.querySelector(sel); const r = el.getBoundingClientRect();
            const t = new Touch({identifier: 2, target: el, clientX: r.left + 10, clientY: r.top + 10});
            el.dispatchEvent(new TouchEvent('touchstart', {touches: [t], targetTouches: [t], changedTouches: [t], bubbles: true}));
            const t2 = new Touch({identifier: 2, target: el, clientX: r.left + 30, clientY: r.top + 10});
            el.dispatchEvent(new TouchEvent('touchmove', {touches: [t2], targetTouches: [t2], changedTouches: [t2], bubbles: true})); }""", sel)
        pg.wait_for_timeout(700)
        self.assertFalse(menu.is_visible(), "挪动后不弹")
        # 纯图片消息：长按图片弹卡片，松手不放大
        isel = '.row[data-id="%d"] img' % self.img
        pg.locator(isel).evaluate("e => e.scrollIntoView({block:'center'})")
        pg.wait_for_timeout(200)
        self.long_press(pg, isel)
        self.assertTrue(menu.is_visible(), "长按图片应出卡片")
        self.assertTrue(pg.evaluate("window.__lpEnd()"))
        pg.wait_for_timeout(150)
        self.assertNotEqual(pg.evaluate("document.getElementById('zoom').style.display"), "flex", "长按松手不该放大")
        pg.keyboard.press("Escape")
        # 轻点图片照旧放大
        pg.locator(isel).tap()
        pg.wait_for_function("() => document.getElementById('zoom').style.display === 'flex'")
        pg.locator("#zoom").tap()
        pg.wait_for_timeout(500)
        # 管理模式下长按不弹
        pg.click("#mng")
        self.long_press(pg, sel)
        self.assertFalse(menu.is_visible())

    def test_system_message_and_switch_clears(self):
        s = chat_mod.chat_append(AID, "工作台", "【工作台】muse 已上线")
        pg = self.page()
        pg.reload()
        pg.wait_for_selector('.sys[data-id="%d"]' % s)
        self.open_menu(pg, '.sys[data-id="%d"] span' % s)
        pg.locator("#rpmenu [data-op=reply]").click()
        self.assertIn("muse 已上线", pg.locator("#rbar").inner_text())
        pg.click('.ag[data-id="%s"]' % AID2)
        pg.wait_for_function("() => !document.getElementById('rbar').classList.contains('on')")
        pg.click('.ag[data-id="%s"]' % AID)
        pg.wait_for_selector('.row[data-id="%d"]' % self.m1)
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m1)
        pg.locator("#rpmenu [data-op=reply]").click()
        self.assertIn("回复 我", pg.locator("#rbar").inner_text())
        pg.locator("#rbX").click()
        self.assertFalse(pg.locator("#rbar").is_visible())

    def test_attachment_send_carries_reply_to(self):
        pg = self.page()
        self.open_menu(pg, '.row[data-id="%d"] .bub' % self.m2)
        pg.locator("#rpmenu [data-op=reply]").click()
        pg.set_input_files("#file", files=[{"name": "a.txt", "mimeType": "text/plain", "buffer": "报价".encode("utf-8")}])
        pg.fill("#input", "附件在这")
        pg.click("#sendBtn")
        pg.wait_for_function("() => !document.getElementById('rbar').classList.contains('on')")
        last = chat_mod.chat_load(AID)[-1]
        self.assertEqual(last["file"]["name"], "a.txt")
        self.assertEqual(last["reply_to"], self.m2)
        pg.locator(".row.me .qt").last.wait_for()
        # 文件消息复制的是文件名（有随附文字时下一行带上）
        pg.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=_Srv.base)
        pg.locator(".row.me .bub small").last.click()
        pg.wait_for_selector("#rpmenu.on")
        pg.locator("#rpmenu [data-op=copy]").click()
        pg.wait_for_selector("#ctoast.on")
        self.assertEqual(pg.evaluate("navigator.clipboard.readText()"), "a.txt\n附件在这")

    def test_screenshots(self):
        if not os.environ.get("REPLY_SHOTS"):
            self.skipTest("REPLY_SHOTS 没设")
        uid = chat_mod.chat_append(AID, "user", "发吧，记得抄送我和财务", meta={"reply_to": self.m2})
        chat_mod.chat_append(AID, AID, "已发出，抄送了你和财务。", meta={"reply_to": uid})
        for theme in ("dark", "light"):
            pg = self.page(theme)
            pg.wait_for_selector(".row .qt")
            pg.evaluate("document.getElementById('msgs').scrollTop = 1e6")
            last = pg.locator(".row:not(.me) .bub").last
            last.click(position={"x": 12, "y": last.bounding_box()["height"] - 8})   # 点正文，不点引用块
            pg.wait_for_selector("#rpmenu.on")
            pg.wait_for_timeout(300)
            pg.screenshot(path="/tmp/menu-%s.png" % theme)
            pg.screenshot(path="/tmp/menu-%s-zoom.png" % theme, clip=self._clip(pg))

    def _clip(self, pg):
        b = pg.locator("#rpmenu").bounding_box()
        x, y = max(0, b["x"] - 260), max(0, b["y"] - 60)
        return {"x": x, "y": y, "width": min(1280 - x, b["width"] + 340), "height": min(860 - y, b["height"] + 140)}


if __name__ == "__main__":
    unittest.main(verbosity=2)
