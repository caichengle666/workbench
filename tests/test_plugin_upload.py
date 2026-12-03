"""User and Agent ZIP intake: both paths end in the approved draft lifecycle."""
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
import io
import json
import os
import shutil
import stat
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer

import app
from wbcore.plugins import packs as ext
from wbcore.plugins import host as ph
from wbcore.plugins import drafts as pd

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


CODE = '''def handle(ctx, name, args):
    return {"ok": True, "message": "pong"}
'''


def package(pid, name=None, page=True, code=CODE, version="1.0.0"):
    manifest = {"id": pid, "name": name or pid, "desc": "ZIP upload integration test", "version": version,
                "api_version": 2, "provides": [{"name": pid + ".ping", "desc": "Return pong", "mode": "read"}]}
    entries = {"manifest.json": json.dumps(manifest).encode("utf-8"), "plugin.py": code.encode("utf-8")}
    if page:
        entries["page/index.html"] = b"<!doctype html><html><body><h1>Upload Preview</h1></body></html>"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in entries.items():
            zf.writestr(path, data)
    return out.getvalue()


def config_package(pid):
    manifest = {"id": pid, "name": "Static page", "desc": "Static-only upload test", "version": "1.0.0", "api_version": 2}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        zf.writestr("page/index.html", b"<!doctype html><html><body><h1>Static page</h1></body></html>")
    return out.getvalue()


def unsafe_package(path, data=b"x", mode=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"id": "bad_zip", "name": "Bad", "version": "1", "api_version": 2}))
        info = zipfile.ZipInfo(path)
        if mode is not None:
            info.create_system = 3
            info.external_attr = (mode & 0xFFFF) << 16
        zf.writestr(info, data)
    return out.getvalue()


class PluginUploadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-plugin-upload-")
        cls.old_base = ph.BASE
        ph.BASE = cls.temp.name
        cls.old_chat = (pd.chat_append, pd.chat_conv_ok, pd.chat_card_done, ph.chat_append)
        pd.chat_card_done = lambda *a, **k: None
        pd.chat_append = lambda *a, **k: 1
        pd.chat_conv_ok = lambda *_: True
        ph.chat_append = lambda *a, **k: 1
        ph._REG.clear()
        ph._scanned = False
        ph._started = False
        app.AUTH["is_default"] = False
        cls.session = "plugin-upload-test-session"
        app._SESSIONS[cls.session] = 4_000_000_000
        tokens = list(app.agent_tokens().items())
        if not tokens:
            raise RuntimeError("test environment has no Agent tokens")
        cls.aid, cls.atok = tokens[0]
        cls.other_aid, cls.other_atok = tokens[1] if len(tokens) > 1 else tokens[0]
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port
        cls.base = "http://127.0.0.1:%d" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        app._SESSIONS.pop(cls.session, None)
        pd.chat_append, pd.chat_conv_ok, pd.chat_card_done, ph.chat_append = cls.old_chat
        ph.BASE = cls.old_base
        ph._REG.clear()
        ph._scanned = False
        cls.temp.cleanup()

    def request(self, method, path, body=None, headers=None, user=True, agent=False):
        h = dict(headers or {})
        if user:
            h.setdefault("Cookie", "wb_sess=" + self.session)
        if not agent and user:
            h.setdefault("X-WB", "1")
        if agent:
            h["Authorization"] = "Bearer " + self.atok
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=40)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        try:
            out = json.loads(raw.decode("utf-8"))
        except Exception:
            out = raw.decode("utf-8", "replace")
        return r.status, out

    def json_user(self, path, payload):
        return self.request("POST", path, json.dumps(payload).encode("utf-8"),
                            {"Content-Type": "application/json"})

    def agent_json(self, path, payload, token=None):
        return self.request("POST", path, json.dumps(payload).encode("utf-8"),
                            {"Content-Type": "application/json", "Authorization": "Bearer " + (token or self.atok)},
                            user=False)

    def raw_user_upload(self, blob, headers=None, path="/api/plugin-admin/upload", user=True):
        h = {"Content-Type": "application/zip", "X-WB": "1"}
        h.update(headers or {})
        return self.request("POST", path, blob, h, user=user)

    def task(self, pid):
        status, data = self.request("GET", "/api/plugin-admin/list")
        self.assertEqual(status, 200)
        return next((t for t in data.get("drafts", []) if t.get("plugin") == pid), None)

    def test_ui_upload_full_lifecycle_over_http(self):
        blob = package("http_sample", "HTTP Sample")
        # Session auth and CSRF are both required for the raw binary UI endpoint.
        status, _ = self.raw_user_upload(blob, user=False)
        self.assertEqual(status, 401)
        status, _ = self.request("POST", "/api/plugin-admin/upload", blob,
                                 {"Content-Type": "application/zip", "Cookie": "wb_sess=" + self.session}, user=False)
        self.assertEqual(status, 403)

        status, data = self.raw_user_upload(blob)
        self.assertEqual(status, 200, data)
        task = data["task"]
        self.assertEqual(task["source"], "ui_upload")
        self.assertEqual(task["status"], "approved")
        self.assertEqual(task["version"], "1.0.0")
        self.assertTrue(task["page"])
        draft = os.path.join(ph.BASE, "plugins_draft", "http_sample")
        formal = os.path.join(ph.BASE, "plugins", "http_sample")
        self.assertTrue(os.path.isfile(os.path.join(draft, "manifest.json")))
        self.assertFalse(os.path.exists(formal), "upload must not install or enable")

        status, html = self.request("GET", "/?mode=plugins&_wb_player_frame=1")
        self.assertEqual(status, 200)
        self.assertIn('id="pl-upload-file"', html)
        self.assertNotIn("把插件文件夹放进服务器", html)

        status, data = self.json_user("/api/plugin-admin/draft-exec", {"task": task["id"], "capability": "ping", "args": {}})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"], data)
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "ready", "task": task["id"]})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.task("http_sample")["status"], "ready")
        self.assertFalse(os.path.exists(formal), "ready still must not install")

        status, data = self.json_user("/api/plugin-admin/draft", {"op": "enable", "task": task["id"]})
        self.assertEqual(status, 200, data)
        self.assertTrue(os.path.isfile(os.path.join(formal, "plugin.py")))
        plugin = next(p for p in data["plugins"] if p["id"] == "http_sample")
        self.assertEqual(plugin["status"], "on")
        status, data = self.json_user("/api/plugins/http_sample/ping", {"args": {}})
        self.assertEqual(status, 200, data)
        self.assertTrue(data.get("ok"))

    def test_static_page_upload_can_ready_without_python_trial(self):
        status, data = self.raw_user_upload(config_package("static_page"))
        self.assertEqual(status, 200, data)
        task = data["task"]
        self.assertFalse(task["test_required"])
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "ready", "task": task["id"]})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.task("static_page")["status"], "ready")
        formal = os.path.join(ph.BASE, "plugins", "static_page")
        self.assertFalse(os.path.exists(formal))
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "enable", "task": task["id"]})
        self.assertEqual(status, 200, data)
        self.assertEqual(next(p for p in data["plugins"] if p["id"] == "static_page")["status"], "on")

    def test_agent_upload_requires_approved_owned_task_and_remains_draft(self):
        status, data = self.agent_json("/api/agent/plugin/propose", {"plugin": "api_sample", "title": "API Sample", "desc": "Upload test"})
        self.assertEqual(status, 200, data)
        tid = data["task"]["id"]
        blob = package("api_sample", "API Sample")
        raw_headers = {"Authorization": "Bearer " + self.atok, "Content-Type": "application/zip", "X-Plugin-Task": tid}
        status, data = self.request("POST", "/api/agent/plugin/upload", blob, raw_headers, user=False)
        self.assertEqual(status, 404, data)
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "plugins_draft", "api_sample", "manifest.json")))

        status, data = self.json_user("/api/plugin-admin/draft", {"op": "approve", "task": tid})
        self.assertEqual(status, 200, data)
        if self.other_atok != self.atok:
            wrong = dict(raw_headers)
            wrong["Authorization"] = "Bearer " + self.other_atok
            status, data = self.request("POST", "/api/agent/plugin/upload", blob, wrong, user=False)
            self.assertEqual(status, 403, data)

        mismatch = package("other_sample", "Wrong ID")
        status, data = self.request("POST", "/api/agent/plugin/upload", mismatch, raw_headers, user=False)
        self.assertEqual(status, 400, data)
        status, data = self.request("POST", "/api/agent/plugin/upload", blob, raw_headers, user=False)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["source"], "agent_upload")
        formal = os.path.join(ph.BASE, "plugins", "api_sample")
        self.assertFalse(os.path.exists(formal), "Agent upload cannot install")

        status, data = self.agent_json("/api/agent/exec", {"plugin": "api_sample", "capability": "ping", "args": {}})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"], data)
        status, data = self.agent_json("/api/agent/plugin/ready", {"plugin": "api_sample", "summary": "ZIP upload test passed"})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.task("api_sample")["status"], "ready")
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "enable", "task": tid})
        self.assertEqual(status, 200, data)
        self.assertTrue(os.path.isfile(os.path.join(formal, "plugin.py")))

    def test_archive_safety_and_first_party_pack_boundary(self):
        traversal = unsafe_package("../escaped.txt")
        status, data = self.raw_user_upload(traversal)
        self.assertEqual(status, 400, data)
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "data", "escaped.txt")))

        symlink = unsafe_package("page/link.js", b"ignored", stat.S_IFLNK | 0o777)
        status, data = self.raw_user_upload(symlink)
        self.assertEqual(status, 400, data)

        mindmap = package("mindmap", "Mindmap")
        status, data = self.raw_user_upload(mindmap)
        self.assertEqual(status, 400, data)
        self.assertIn("内置插件包", data["msg"])
        self.assertNotIn("mindmap", [t.get("plugin") for t in pd.list_tasks()])

    def ready_and_enable(self, task):
        status, data = self.json_user("/api/plugin-admin/draft-exec", {"task": task["id"], "capability": "ping", "args": {}})
        self.assertEqual(status, 200, data)
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "ready", "task": task["id"]})
        self.assertEqual(status, 200, data)
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "enable", "task": task["id"]})
        self.assertEqual(status, 200, data)
        return data

    def test_upload_reads_manifest_desc_first(self):
        status, data = self.raw_user_upload(package("desc_sample"))
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["desc"], "ZIP upload integration test")

    def test_retired_plugin_id_cannot_be_uploaded(self):
        status, data = self.raw_user_upload(package("example", "Retired sample"))
        self.assertEqual(status, 400, data)
        self.assertIn("退役", data["msg"])
        self.assertNotIn("example", [t.get("plugin") for t in pd.list_tasks(all_=True)])
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "plugins_draft", "example")))

    def test_same_id_can_be_uploaded_again_after_enable(self):
        status, data = self.raw_user_upload(package("again_on", version="1.0.0"))
        self.assertEqual(status, 200, data)
        self.ready_and_enable(data["task"])
        draft = os.path.join(ph.BASE, "plugins_draft", "again_on")
        self.assertFalse(os.path.exists(draft), "启用成功后草稿目录应移到备份")
        archived = [x for x in os.listdir(os.path.join(ph.BASE, "data", "plugin_draft_archive")) if "-again_on-" in x]
        self.assertEqual(len(archived), 1)
        status, data = self.raw_user_upload(package("again_on", version="2.0.0"))
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["version"], "2.0.0")
        self.assertTrue(data["task"]["upgrade"])
        self.ready_and_enable(data["task"])
        with open(os.path.join(ph.BASE, "plugins", "again_on", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], "2.0.0")

    def test_same_id_can_be_uploaded_again_after_cancel(self):
        status, data = self.raw_user_upload(package("again_off"))
        self.assertEqual(status, 200, data)
        status, out = self.json_user("/api/plugin-admin/draft", {"op": "cancel", "task": data["task"]["id"]})
        self.assertEqual(status, 200, out)
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "plugins_draft", "again_off")))
        status, data = self.raw_user_upload(package("again_off", version="1.0.1"))
        self.assertEqual(status, 200, data)
        self.assertEqual(data["task"]["status"], "approved")
        self.assertEqual(data["task"]["version"], "1.0.1")

    def test_leftover_draft_of_finished_upload_is_replaced(self):
        # 老版本留下的草稿目录（任务已取消但目录还在）：再上传同一 id 走「备份 → 替换」
        status, data = self.raw_user_upload(package("legacy_left"))
        self.assertEqual(status, 200, data)
        draft = os.path.join(ph.BASE, "plugins_draft", "legacy_left")
        with pd._lock:
            tasks = pd._load()
            tasks[data["task"]["id"]]["status"] = "cancelled"
            pd._save(tasks)
        self.assertTrue(os.path.isdir(draft))
        status, data = self.raw_user_upload(package("legacy_left", version="3.0.0"))
        self.assertEqual(status, 200, data)
        with open(os.path.join(draft, "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], "3.0.0")

    def test_agents_cannot_write_other_agents_or_user_uploaded_drafts(self):
        if self.other_atok == self.atok:
            self.skipTest("需要两个 Agent 令牌")
        status, data = self.agent_json("/api/agent/plugin/propose", {"plugin": "owned_draft", "title": "Owned", "desc": "H1"})
        self.assertEqual(status, 200, data)
        tid = data["task"]["id"]
        status, data = self.json_user("/api/plugin-admin/draft", {"op": "approve", "task": tid})
        self.assertEqual(status, 200, data)
        path = "plugins_draft/owned_draft/manifest.json"
        manifest = json.dumps({"id": "owned_draft", "name": "Owned", "desc": "H1", "version": "1", "api_version": 2,
                               "provides": [{"name": "owned_draft.ping", "desc": "p", "mode": "read"}]})
        status, data = self.agent_json("/api/agent/fs/write", {"path": path, "content": manifest})
        self.assertEqual(status, 200, data)
        status, data = self.agent_json("/api/agent/fs/write", {"path": "plugins_draft/owned_draft/plugin.py", "content": CODE})
        self.assertEqual(status, 200, data)
        status, data = self.agent_json("/api/agent/exec", {"plugin": "owned_draft", "capability": "ping", "args": {}})
        self.assertTrue(data.get("ok"), data)
        self.assertTrue(self.task("owned_draft")["tested_ok"])

        # 别的 Agent：写、删都被拒，文件不变，试跑记录也不受影响
        status, data = self.agent_json("/api/agent/fs/write", {"path": path, "content": "{}"}, token=self.other_atok)
        self.assertEqual(status, 403, data)
        status, data = self.agent_json("/api/agent/fs/delete", {"path": path}, token=self.other_atok)
        self.assertEqual(status, 403, data)
        with open(os.path.join(ph.BASE, "plugins_draft", "owned_draft", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), manifest)
        self.assertTrue(self.task("owned_draft")["tested_ok"])

        # 任务所属 Agent 写/删之后，之前的试跑通过记录作废
        status, data = self.agent_json("/api/agent/fs/write", {"path": "plugins_draft/owned_draft/README.md", "content": "x"})
        self.assertEqual(status, 200, data)
        self.assertFalse(self.task("owned_draft")["tested_ok"])
        status, data = self.agent_json("/api/agent/exec", {"plugin": "owned_draft", "capability": "ping", "args": {}})
        self.assertTrue(self.task("owned_draft")["tested_ok"])
        status, data = self.agent_json("/api/agent/fs/delete", {"path": "plugins_draft/owned_draft/README.md"})
        self.assertEqual(status, 200, data)
        self.assertFalse(self.task("owned_draft")["tested_ok"])

        # 用户上传的草稿：任何 Agent 都不能写、不能删
        status, data = self.raw_user_upload(package("user_owned"))
        self.assertEqual(status, 200, data)
        target = os.path.join(ph.BASE, "plugins_draft", "user_owned", "plugin.py")
        with open(target, encoding="utf-8") as f:
            original = f.read()
        for token in (self.atok, self.other_atok):
            status, data = self.agent_json("/api/agent/fs/write", {"path": "plugins_draft/user_owned/plugin.py",
                                                                    "content": "def handle(ctx, name, args):\n    return {}\n"}, token=token)
            self.assertEqual(status, 403, data)
            status, data = self.agent_json("/api/agent/fs/delete", {"path": "plugins_draft/user_owned/plugin.py"}, token=token)
            self.assertEqual(status, 403, data)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), original)

    def raw_post(self, content_length, body=b""):
        import socket
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            sock.sendall(("POST /api/agent/fs/write HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                          "Content-Length: %s\r\n\r\n" % content_length).encode("ascii") + body)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            return int(data.split(b" ", 2)[1])
        finally:
            sock.close()

    def test_bad_content_length_is_rejected_before_reading_body(self):
        # 负数/非数字：在读请求体、鉴权之前直接 400，不会挂着一直读（客户端这里不发请求体、也不关连接）
        for bad in ("-1", "-30000000", "abc", "1e3", "12 34"):
            self.assertEqual(self.raw_post(bad), 400, bad)
        self.assertEqual(self.raw_post("2", b"{}"), 401)   # 正常长度照旧走到鉴权

    @unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium unavailable")
    def test_real_browser_file_upload_preview_test_ready_enable(self):
        blob = package("ui_browser", "Browser Upload Sample")
        playwright = sync_playwright().start()
        browser = None
        try:
            browser = playwright.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            context.add_cookies([{"name": "wb_sess", "value": self.session, "url": self.base}])
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(self.base + "/?mode=plugins&_wb_player_frame=1", wait_until="load")
            page.locator("#pl-upload-file").wait_for(state="visible")
            page.locator("#pl-upload-file").set_input_files({"name": "ui_browser.zip", "mimeType": "application/zip", "buffer": blob})
            page.get_by_role("button", name="上传 ZIP 并校验").click()
            page.get_by_text("已放入草稿", exact=False).wait_for(timeout=10000)
            # 页面上还有前面用例留下的其他草稿，也有「预览页面」「试跑此能力」等同名按钮：一律限定在本插件这一行里点。
            row = page.locator(".pl-dr").filter(has=page.locator(".pl-meta", has_text="ui_browser"))
            row.wait_for(state="visible")

            row.get_by_role("button", name="预览页面").click()
            frame = page.frame_locator(".pl-pv iframe")
            self.assertEqual(frame.locator("h1").inner_text(), "Upload Preview")
            page.get_by_role("button", name="关闭").click()

            page.once("dialog", lambda dialog: dialog.accept("{}"))
            row.get_by_role("button", name="试跑此能力").click()
            row.get_by_text("最近一次试跑通过", exact=False).wait_for(timeout=10000)
            row.get_by_role("button", name="标记为 ready（仍未启用）").click()
            page.once("dialog", lambda dialog: dialog.accept())
            row.get_by_role("button", name="启用", exact=True).click()
            page.locator("#pl-ui_browser .pl-st.on").wait_for(timeout=10000)
            status, result = page.evaluate("""async () => {
                const r = await fetch('/api/plugins/ui_browser/ping', {method:'POST',
                    headers:{'Content-Type':'application/json','X-WB':'1'}, body:JSON.stringify({args:{}})});
                return [r.status, await r.json()];
            }""")
            self.assertEqual(status, 200, result)
            self.assertTrue(result.get("ok"), result)
            self.assertEqual(page_errors, [], "插件管理页有未处理的 JS 错误")
        finally:
            if browser:
                browser.close()
            playwright.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
