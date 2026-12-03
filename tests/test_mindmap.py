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
import concurrent.futures
import http.client
import json
import shutil
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

import app
from wbcore import handler as handler_module
from wbcore.plugins import packs as ext_module
from wbcore import mindmap as store
from wbcore.chat import CHAT_AGENTS
from packs.mindmap import agent as mm_agent

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


class MindMapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-mindmap-test-")
        store.MINDMAP_DIR = cls.temp.name
        store.MINDMAP_FILE = os.path.join(cls.temp.name, "mindmap.json")
        store.MINDMAP_LOCK = os.path.join(cls.temp.name, "mindmap.lock")
        cls.token = "mindmap-test-session"
        app.AUTH["is_default"] = False
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.pack_state_patch = patch.object(ext_module, "_packs_state", return_value={"mindmap": True})
        cls.pack_state_patch.start()
        ext_module._enabled_cache["map"] = None
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)
        app._SESSIONS.pop(cls.token, None)
        cls.pack_state_patch.stop()
        ext_module._enabled_cache["map"] = None
        cls.temp.cleanup()

    def setUp(self):
        for path in (store.MINDMAP_FILE, store.MINDMAP_LOCK):
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        for name in os.listdir(self.temp.name):      # 多张导图：data/mindmaps/、mindmap_undo/、撤销 / 任务文件
            path = os.path.join(self.temp.name, name)
            if os.path.isdir(path):
                shutil.rmtree(path)
            elif name.startswith("mindmap"):
                os.remove(path)

    def request(self, method, path, payload=None, authenticated=True, csrf=True):
        headers = {"Connection": "close"}
        if authenticated:
            headers["Cookie"] = "wb_sess=" + self.token
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
            if csrf:
                headers["X-WB"] = "1"
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        result = (response.status, {k.lower(): v for k, v in response.getheaders()}, raw)
        conn.close()
        return result

    def save_payload(self, revision=0, title="项目梳理", text="根节点"):
        return {"schema_version": 1, "revision": revision, "title": title,
                "nodes": [{"id": "a" * 32, "text": text, "x": 600, "y": 400, "color": "teal"}],
                "edges": []}

    def test_auth_csrf_page_and_versioned_assets(self):
        status, _, _ = self.request("GET", "/api/mindmap", authenticated=False)
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/mindmap/save", self.save_payload(), csrf=False)
        self.assertEqual(status, 403)
        status, _, raw = self.request("GET", "/?mode=mindmap&_wb_player_frame=1")
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        html = raw.decode("utf-8")
        self.assertIn("/static/mindmap.css?v=20261203mm19", html)
        self.assertIn("/static/mindmap.js?v=20261203mm19", html)
        self.assertIn("默认关闭；必须逐条勾选消息", html)
        self.assertIn("没有可恢复、可取消的导图任务中心", html)
        self.assertIn("mmPreviewBtn", html)
        for path, ctype in (("/static/mindmap.css?v=20261203mm19", "text/css; charset=utf-8"),
                            ("/static/mindmap.js?v=20261203mm19", "text/javascript; charset=utf-8")):
            status, headers, body = self.request("GET", path, authenticated=False)
            self.assertEqual(status, 200)
            self.assertIn("text/html", headers["content-type"])
            self.assertNotIn(ctype, headers["content-type"])
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["content-type"], ctype)
            self.assertTrue(body)

    def test_agent_routes_require_auth_csrf_and_expose_review_preview(self):
        request_id = "a" * 32
        selection = {"request_id": request_id, "base_revision": 0, "agents": [CHAT_AGENTS[0][0]],
                     "sources": {"map": True, "records": [], "notes": [], "todos": [],
                                 "private_chats": [], "groups": []}}
        status, _, _ = self.request("GET", "/api/mindmap/agent/undo", authenticated=False)
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/mindmap/agent/preview", selection, authenticated=False)
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/mindmap/agent/preview", selection, csrf=False)
        self.assertEqual(status, 403)
        expected = {"request_id": request_id, "base_revision": 0, "preview_hash": "b" * 64,
                    "previews": [{"agent": CHAT_AGENTS[0][0], "name": CHAT_AGENTS[0][1], "prompt": "review text"}]}
        with patch.object(mm_agent, "build_preview", return_value=expected):
            status, _, raw = self.request("POST", "/api/mindmap/agent/preview", selection)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["previews"][0]["prompt"], "review text")
        with patch.object(mm_agent, "parse_proposal", return_value={"status": "pending"}) as parse:
            status, _, raw = self.request("GET", "/api/mindmap/agent/result?agent=%s&request_id=%s" %
                                          (CHAT_AGENTS[0][0], request_id))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["status"], "pending")
        parse.assert_called_once_with(CHAT_AGENTS[0][0], request_id)

    def test_save_read_revision_conflict_and_private_atomic_files(self):
        status, _, raw = self.request("GET", "/api/mindmap")
        self.assertEqual(status, 200)
        empty = json.loads(raw)["map"]
        self.assertEqual(empty["revision"], 0)
        status, _, raw = self.request("POST", "/api/mindmap/save", self.save_payload())
        self.assertEqual(status, 200, raw.decode("utf-8", "replace"))
        saved = json.loads(raw)["map"]
        self.assertEqual(saved["revision"], 1)
        status, _, raw = self.request("GET", "/api/mindmap")
        self.assertEqual(json.loads(raw)["map"], saved)
        self.assertEqual(os.stat(os.path.join(store.maps_dir(), "main.json")).st_mode & 0o777, 0o600)   # 多张导图后 main 存在 data/mindmaps/main.json
        self.assertFalse(os.path.exists(store.MINDMAP_FILE))
        self.assertEqual(os.stat(store.MINDMAP_LOCK).st_mode & 0o777, 0o600)

        stale = self.save_payload(revision=0, title="旧标签页")
        status, _, raw = self.request("POST", "/api/mindmap/save", stale)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw)["map"]["title"], "项目梳理")

    def test_strict_schema_limits_and_edges(self):
        invalid = [
            self.save_payload(text=""),
            self.save_payload(text="x" * 181),
            {**self.save_payload(), "schema_version": 2},
            {**self.save_payload(), "unexpected": True},
            {**self.save_payload(), "nodes": [{"id": "x", "text": "a", "x": 1, "y": 1, "color": "teal"}]},
            {**self.save_payload(), "nodes": [self.save_payload()["nodes"][0], self.save_payload()["nodes"][0]]},
            {**self.save_payload(), "nodes": [{**self.save_payload()["nodes"][0], "x": float("inf")}]},
            {**self.save_payload(), "edges": [{"from": "a" * 32, "to": "b" * 32}]},
            {**self.save_payload(), "edges": [{"from": "a" * 32, "to": "a" * 32}]},
            {**self.save_payload(), "edges": [{"from": "a" * 32, "to": "b" * 32, "label": "bad"}]},
        ]
        for payload in invalid:
            with self.subTest(payload=payload):
                status, _, _ = self.request("POST", "/api/mindmap/save", payload)
                self.assertEqual(status, 400)
        huge = self.save_payload(text="x")
        huge["nodes"] = [{"id": ("%032x" % (i + 1)), "text": "n", "x": i, "y": i, "color": "teal"}
                        for i in range(store.MINDMAP_MAX_NODES + 1)]
        status, _, _ = self.request("POST", "/api/mindmap/save", huge)
        self.assertEqual(status, 400)

    def test_only_one_concurrent_write_with_same_revision_wins(self):
        def write(title):
            conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=8)
            body = json.dumps(self.save_payload(title=title), ensure_ascii=False).encode("utf-8")
            conn.request("POST", "/api/mindmap/save", body=body,
                         headers={"Connection": "close", "Cookie": "wb_sess=" + self.token,
                                  "Content-Type": "application/json", "X-WB": "1"})
            response = conn.getresponse(); status = response.status; response.read(); conn.close(); return status
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            statuses = sorted(pool.map(write, ("页面 A", "页面 B")))
        self.assertEqual(statuses, [200, 409])
        self.assertEqual(store.mindmap_load()["revision"], 1)

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_desktop_mobile_editor_autosave_xss_and_exports(self):
        payload = self.save_payload(text='<img src=x onerror="window.__mmxss=1">')
        status, _, _ = self.request("POST", "/api/mindmap/save", payload)
        self.assertEqual(status, 200)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            manager = context.new_page()
            manager.goto(self.base + "/?mode=plugins&_wb_player_frame=1", wait_until="domcontentloaded")
            manager.wait_for_selector("#pl-mindmap", timeout=10000)
            self.assertIn("我的插件", manager.locator("#pl-mindmap").evaluate(
                "e => { let x = e.previousElementSibling; while (x && x.tagName !== 'H3') x = x.previousElementSibling; return x ? x.textContent : ''; }"))
            manager.close()
            page = context.new_page()
            page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1", wait_until="domcontentloaded")
            page.wait_for_selector("#mmSaveNow", timeout=10000)
            self.assertEqual(page.locator("#mmSaveNow").inner_text(), "立即保存")
            page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=10000)
            page.wait_for_selector(".mm-node", timeout=10000)
            self.assertEqual(page.locator(".mm-node img").count(), 0)
            self.assertEqual(page.evaluate("window.__mmxss || 0"), 0)
            light_bg = page.locator(".mm-canvas-wrap").evaluate("e => getComputedStyle(e).backgroundColor")
            page.evaluate("document.documentElement.setAttribute('data-theme','dark')")
            dark_bg = page.locator(".mm-canvas-wrap").evaluate("e => getComputedStyle(e).backgroundColor")
            self.assertNotEqual(light_bg, dark_bg, "画布颜色应跟随工作台浅/深主题")
            page.set_viewport_size({"width": 320, "height": 780})
            self.assertFalse(page.locator("#mindmapApp").evaluate("e => e.scrollWidth > e.clientWidth + 1"))
            self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), "320px 页面不应横向溢出")
            page.wait_for_selector(".mm-agent-check", timeout=10000)
            page.locator(".mm-agent-check").first.check()
            page.locator("#mmPreviewBtn").click()
            page.wait_for_selector(".mm-preview-card", timeout=10000)
            self.assertIn("收件方", page.locator(".mm-preview-card summary").inner_text())
            self.assertIn("MINDMAP_SUGGESTION", page.locator(".mm-prompt").inner_text())
            self.assertFalse(page.locator(".mm-agent-panel").evaluate("e => e.scrollWidth > e.clientWidth + 1"),
                             "320px Agent 面板不应横向溢出")
            self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"),
                             "320px 实际提示词预览不应造成页面横向溢出")
            page.locator("#mmTitle").fill("预览后修改标题")
            self.assertEqual(page.locator(".mm-preview-card").count(), 0, "上下文变化后须清除旧提示词预览")
            self.assertTrue(page.locator("#mmSendBtn").is_disabled(), "上下文变化后须重新预览才能发送")
            page.wait_for_function("document.querySelector('#mmStatus').textContent.includes('已保存')", timeout=10000)
            page.evaluate("""() => {
              const realFetch = window.fetch.bind(window);
              window.__mmSaveRequests = 0;
              window.fetch = async function(url, options) {
                if (String(url).includes('/api/mindmap/save')) {
                  window.__mmSaveRequests++;
                  await new Promise(resolve => setTimeout(resolve, 900));
                }
                return realFetch(url, options);
              };
            }""")
            page.locator("#mmTitle").fill("自动保存和预览并发回归")
            page.wait_for_function("window.__mmSaveRequests === 1", timeout=5000)
            page.locator("#mmPreviewBtn").click()
            page.wait_for_selector(".mm-preview-card", timeout=10000)
            self.assertEqual(page.evaluate("window.__mmSaveRequests"), 1,
                             "自动保存在途时生成 Agent 预览应等待同一请求，不能重复提交旧 revision")
            page.wait_for_function("document.querySelector('#mmStatus').dataset.state === 'saved'", timeout=10000)
            page.locator(".mm-node").click()
            page.locator("#mmAdd").click()
            page.locator("#mmNodeText").fill("移动端新增节点")
            page.locator('.mm-swatch[data-color="blue"]').click()
            page.wait_for_function("document.querySelector('#mmStatus').textContent.includes('已保存')", timeout=10000)
            page.locator("#mmAdd").click()
            page.locator("#mmNodeText").fill("再加一个节点")
            page.wait_for_function("document.querySelector('#mmStatus').textContent.includes('已保存')", timeout=10000)
            page.locator("#mmConnect").click()
            page.locator(".mm-node").nth(0).click()
            page.locator(".mm-node").nth(2).click()
            page.wait_for_function("document.querySelector('#mmStatus').textContent.includes('已保存')", timeout=10000)
            page.set_viewport_size({"width": 390, "height": 844})
            self.assertFalse(page.locator("#mindmapApp").evaluate("e => e.scrollWidth > e.clientWidth + 1"))
            self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), "390px 页面不应横向溢出")
            status, _, raw = self.request("GET", "/api/mindmap")
            self.assertEqual(status, 200)
            saved = json.loads(raw)["map"]
            self.assertEqual(len(saved["nodes"]), 3)
            self.assertEqual(saved["nodes"][1]["color"], "blue")
            self.assertEqual(len(saved["edges"]), 3)
            page.locator(".mm-edge-hit").first.click()
            self.assertTrue(page.locator("#mmDeleteEdge").is_visible())
            page.once("dialog", lambda dialog: dialog.accept())
            page.locator("#mmDeleteEdge").click()
            page.wait_for_function("document.querySelector('#mmStatus').textContent.includes('已保存')", timeout=10000)
            status, _, raw = self.request("GET", "/api/mindmap")
            self.assertEqual(status, 200)
            saved = json.loads(raw)["map"]
            self.assertEqual(len(saved["edges"]), 2)
            with page.expect_download() as dl:
                page.locator("#mmExportJson").click()
            self.assertTrue(dl.value.suggested_filename.endswith(".json"))
            with page.expect_download(timeout=10000) as dl:
                page.locator("#mmExportPng").click()
            self.assertTrue(dl.value.suggested_filename.endswith(".png"))
            page.set_viewport_size({"width": 1280, "height": 900})
            self.assertFalse(page.locator("#mindmapApp").evaluate("e => e.scrollWidth > e.clientWidth + 1"))
            browser.close()

    @unittest.skipIf(sync_playwright is None, "Playwright is not installed")
    def test_png_export_covers_all_nodes_and_keeps_text_readable_in_both_themes(self):
        """PNG 导出回归：负坐标/贴边/超长文字/多种颜色，深浅主题下节点完整且字和底色对比足够。"""
        import base64
        import math
        node_w, node_h, pad, title_h = 220, 72, 60, 56
        long_text = "经济的第一源动力：分工、交换、价格信号与制度激励共同推动生产率提升，并且这段文字明显超过两行"
        maps = {
            "moderate": {"schema_version": 1, "revision": 7, "title": "经济学：经济的第一源动力",
                         "nodes": [
                             {"id": "1" * 32, "text": "负坐标根节点", "x": -300, "y": -200, "color": "teal"},
                             {"id": "2" * 32, "text": long_text, "x": 0, "y": 0, "color": "blue"},
                             {"id": "3" * 32, "text": "贴右边 amber node with Latin text", "x": 1500, "y": 60, "color": "amber"},
                             {"id": "4" * 32, "text": "玫瑰色两行节点：稀缺性与机会成本", "x": 700, "y": 900, "color": "rose"},
                             {"id": "5" * 32, "text": "紫", "x": 200, "y": 1100, "color": "violet"},
                         ],
                         "edges": [{"from": "1" * 32, "to": "2" * 32}, {"from": "2" * 32, "to": "3" * 32},
                                   {"from": "2" * 32, "to": "4" * 32}, {"from": "4" * 32, "to": "5" * 32}]},
            "huge": {"schema_version": 1, "revision": 8, "title": "超大导图",
                     "nodes": [
                         {"id": "6" * 32, "text": "左上角", "x": 0, "y": 0, "color": "teal"},
                         {"id": "7" * 32, "text": "右上角", "x": 5000, "y": 0, "color": "blue"},
                         {"id": "8" * 32, "text": "左下角", "x": 0, "y": 5000, "color": "amber"},
                         {"id": "9" * 32, "text": "右下角" + long_text, "x": 5000, "y": 5000, "color": "rose"},
                     ],
                     "edges": [{"from": "6" * 32, "to": "9" * 32}]},
        }
        current = {"map": maps["moderate"]}

        def layout(m, png_w, png_h):
            xs = [n["x"] for n in m["nodes"]]
            ys = [n["y"] for n in m["nodes"]]
            min_x, max_x = min(xs) - node_w / 2, max(xs) + node_w / 2
            min_y, max_y = min(ys) - node_h / 2, max(ys) + node_h / 2
            title_w = sum(20 if ord(c) > 255 else 11 for c in m["title"]) + pad * 2
            span_w = max_x - min_x + pad * 2
            bw = max(360, title_w, span_w)
            bh = max(240, max_y - min_y + pad * 2 + title_h)
            factor = png_w / bw
            self.assertLessEqual(abs(math.ceil(bh * factor) - png_h), 2, "PNG 高宽比应与导图包围盒一致")
            off_x = pad - min_x + max(0, (bw - span_w) / 2)
            off_y = pad + title_h - min_y
            boxes = [{"id": n["id"], "color": n["color"],
                      "l": (n["x"] + off_x - node_w / 2) * factor, "t": (n["y"] + off_y - node_h / 2) * factor,
                      "r": (n["x"] + off_x + node_w / 2) * factor, "b": (n["y"] + off_y + node_h / 2) * factor}
                     for n in m["nodes"]]
            return factor, boxes

        sample_js = """async ([b64, boxes, factor]) => {
          const img = new Image();
          img.src = 'data:image/png;base64,' + b64;
          await img.decode();
          const c = document.createElement('canvas'); c.width = img.naturalWidth; c.height = img.naturalHeight;
          const ctx = c.getContext('2d'); ctx.drawImage(img, 0, 0);
          const lum = (r, g, b) => { const f = v => { v /= 255; return v <= .03928 ? v / 12.92 : Math.pow((v + .055) / 1.055, 2.4); }; return .2126 * f(r) + .7152 * f(g) + .0722 * f(b); };
          const ratio = (a, b) => { const x = lum(...a), y = lum(...b); return (Math.max(x, y) + .05) / (Math.min(x, y) + .05); };
          const px = (data, w, x, y) => { const i = (Math.round(y) * w + Math.round(x)) * 4; return [data[i], data[i + 1], data[i + 2]]; };
          const all = ctx.getImageData(0, 0, c.width, c.height).data;
          const canvasBg = px(all, c.width, 2, 2);
          return boxes.map(box => {
            const x0 = Math.ceil(box.l + 18 * factor), x1 = Math.floor(box.r - 18 * factor);
            const y0 = Math.ceil(box.t + 6 * factor), y1 = Math.floor(box.b - 6 * factor);
            const counts = new Map(); const pixels = [];
            const d = ctx.getImageData(x0, y0, x1 - x0, y1 - y0).data;
            for (let i = 0; i < d.length; i += 4) { const p = [d[i], d[i + 1], d[i + 2]]; pixels.push(p); const k = p.join(','); counts.set(k, (counts.get(k) || 0) + 1); }
            const fill = [...counts.entries()].sort((a, b) => b[1] - a[1])[0][0].split(',').map(Number);
            let maxRatio = 1, textPixels = 0;
            for (const p of pixels) { const r = ratio(p, fill); if (r > maxRatio) maxRatio = r; if (r > 3) textPixels++; }
            const cy = (box.t + box.b) / 2, cx = (box.l + box.r) / 2;
            const edges = [px(all, c.width, box.l + 6 * factor, cy), px(all, c.width, box.r - 6 * factor, cy),
                           px(all, c.width, cx, box.t + 4 * factor), px(all, c.width, cx, box.b - 4 * factor)];
            return {id: box.id, color: box.color, fill, maxRatio, textPixels, canvasBg,
                    edgesMatchFill: edges.every(p => p.every((v, i) => Math.abs(v - fill[i]) <= 6))};
          });
        }"""
        os.makedirs("/tmp/shots_export", exist_ok=True)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium", args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
            context.add_cookies([{"name": "wb_sess", "value": self.token, "url": self.base}])
            page = context.new_page()
            page.route("**/api/mindmap?id=*", lambda route: route.fulfill(
                status=200, content_type="application/json",
                body=json.dumps({"ok": True, "map": current["map"]}, ensure_ascii=False)))

            def export(theme, name):
                page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
                with page.expect_download(timeout=20000) as dl:
                    page.locator("#mmExportPng").click()
                path = "/tmp/shots_export/" + name
                dl.value.save_as(path)
                with open(path, "rb") as fh:
                    raw = fh.read()
                self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
                import struct
                width, height = struct.unpack(">II", raw[16:24])
                return raw, width, height

            def screen_colors():
                # 开着背景壁纸时屏幕面板是半透明的（body.has-bg），导出刻意用不透明的主题面板色；
                # 比对时临时去掉壁纸，读屏幕本身的主题配色，读完再恢复。
                return page.evaluate("""() => { const hadBg = document.body.classList.contains('has-bg'); document.body.classList.remove('has-bg');
                  try { return Object.fromEntries([...document.querySelectorAll('.mm-node')].map(g => {
                  const c = document.createElement('canvas').getContext('2d');
                  const rgb = v => { c.fillStyle = '#000'; c.fillStyle = v; c.fillRect(0, 0, 1, 1); return [...c.getImageData(0, 0, 1, 1).data].slice(0, 3); };
                  return [g.dataset.id, {fill: rgb(getComputedStyle(g.querySelector('rect')).fill),
                                         text: rgb(getComputedStyle(g.querySelector('text')).fill)}];
                  })); } finally { if (hadBg) document.body.classList.add('has-bg'); } }""")

            page.goto(self.base + "/?mode=mindmap&_wb_player_frame=1", wait_until="domcontentloaded")
            page.wait_for_selector(".mm-node", timeout=10000)
            m = maps["moderate"]
            for theme in ("dark", "light"):
                raw, width, height = export(theme, "mindmap-export-%s.png" % theme)
                factor, boxes = layout(m, width, height)
                self.assertGreaterEqual(factor, 1.5, "中等导图导出倍率应至少 1.5，文字才清晰")
                self.assertLessEqual(width * height, 16_200_000)
                screen = screen_colors()
                results = page.evaluate(sample_js, [base64.b64encode(raw).decode("ascii"), boxes, factor])
                for box, res in zip(boxes, results):
                    self.assertGreaterEqual(box["l"], 0, (theme, box))
                    self.assertGreaterEqual(box["t"], 0, (theme, box))
                    self.assertLessEqual(box["r"], width, (theme, box))
                    self.assertLessEqual(box["b"], height, (theme, box))
                    self.assertTrue(res["edgesMatchFill"], "%s 主题节点四边都应完整画出：%r" % (theme, res))
                    self.assertGreaterEqual(res["maxRatio"], 4.5, "%s 主题节点文字与底色对比不足：%r" % (theme, res))
                    self.assertGreater(res["textPixels"], 40, "%s 主题节点内应有可辨认的文字像素：%r" % (theme, res))
                    on_screen = screen[res["id"]]
                    self.assertEqual(on_screen["text"], [226, 232, 240] if theme == "dark" else [30, 41, 59])
                    for got, want in zip(res["fill"], on_screen["fill"]):
                        self.assertLessEqual(abs(got - want), 4, "%s 主题导出底色应与屏幕一致：%r vs %r" % (theme, res, on_screen))
                fills = {tuple(r["fill"]) for r in results}
                self.assertEqual(len(fills), 5, "五种颜色的节点底色应各不相同")
                expected_bg = [15, 23, 38] if theme == "dark" else [248, 250, 252]
                self.assertEqual(results[0]["canvasBg"], expected_bg)

            current["map"] = maps["huge"]
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector(".mm-node", timeout=10000)
            raw, width, height = export("light", "mindmap-export-huge-light.png")
            self.assertLessEqual(width * height, 16_200_000, "超大导图需控制总像素，防止浏览器内存溢出")
            factor, boxes = layout(maps["huge"], width, height)
            results = page.evaluate(sample_js, [base64.b64encode(raw).decode("ascii"), boxes, factor])
            for box, res in zip(boxes, results):
                self.assertTrue(0 <= box["l"] and 0 <= box["t"] and box["r"] <= width and box["b"] <= height, box)
                self.assertTrue(res["edgesMatchFill"], res)
                self.assertGreaterEqual(res["maxRatio"], 3, res)
            browser.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
