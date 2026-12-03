"""Agent 插件草稿区（wbcore/plugins/drafts.py）回归测试：提议 → 用户点「做」→ 只写草稿 → 子进程试跑 → 交付 → 用户点「启用」。

用法：python3 tests/test_plugin_draft.py   （只用标准库；插件目录和数据都在临时目录里）
"""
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
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

import app
from wbcore.plugins import host as ph
from wbcore.plugins import drafts as pd
from wbcore.plugins import agent_tools as pt
from wbcore import chat as wchat

MANIFEST = {"id": "price_note", "name": "价格备注", "desc": "记一个价格并提醒", "version": "0.1.0", "api_version": 2,
            "provides": [{"name": "price_note.save", "desc": "记价格", "mode": "write", "schema": {"price": {"type": "number"}}},
                         {"name": "price_note.show", "desc": "看价格", "mode": "read"}]}
CODE = '''def handle(ctx, name, args):
    if name == "price_note.save":
        ctx.store.set("price", args.get("price"))
        ctx.notify("价格记下了：%s" % args.get("price"))
        print("saved")
        return {"ok": True, "data": ctx.store.get("price")}
    return {"ok": True, "data": ctx.store.get("price")}
'''


class DraftTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="wbp-draft-test-")
        cls._old_base = ph.BASE
        ph.BASE = cls.temp.name
        cls.sent = []
        cls._old = (pd.chat_append, pd.chat_conv_ok, ph.chat_append, pd.chat_card_done)
        pd.chat_card_done = lambda *a, **k: None
        pd.chat_append = lambda conv, sender, text, **kw: cls.sent.append((conv, sender, text)) or 1
        pd.chat_conv_ok = lambda c: True
        ph.chat_append = lambda conv, sender, text, **kw: cls.sent.append((conv, sender, text)) or 1
        ph._REG.clear()
        ph._scanned = False
        ph._started = False
        app.AUTH["is_default"] = False
        cls.token = "draft-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.aid, cls.atok = next(iter(app.agent_tokens().items()))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        app._SESSIONS.pop(cls.token, None)
        pd.chat_append, pd.chat_conv_ok, ph.chat_append, pd.chat_card_done = cls._old
        ph.BASE = cls._old_base
        ph._REG.clear()
        ph._scanned = False
        cls.temp.cleanup()

    def http(self, method, path, payload=None, agent=False, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=40)
        h = {"Content-Type": "application/json"}
        if agent:
            h["Authorization"] = "Bearer " + self.atok
        else:
            h.update({"Cookie": "wb_sess=" + self.token, "X-WB": "1"})
            if method == "POST":
                h.update({"Origin": "http://127.0.0.1:%d" % self.port, "Sec-Fetch-Site": "same-origin"})
        for k, v in (headers or {}).items():
            if v is None:
                h.pop(k, None)
            else:
                h[k] = v
        c.request(method, path, body=json.dumps(payload).encode() if payload is not None else None, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw.decode("utf-8"))

    def a(self, path, payload=None):
        return self.http("POST" if payload is not None else "GET", path, payload, agent=True)

    def write(self, rel, content):
        return self.a("/api/agent/fs/write", {"path": "plugins_draft/price_note/" + rel, "content": content})

    def task(self):
        s, d = self.http("GET", "/api/plugin-admin/list")
        return next((t for t in d["drafts"] if t["plugin"] == "price_note"), None)

    def test_flow(self):
        # 没提议、没同意都不能写
        s, d = self.write("manifest.json", "{}")
        self.assertEqual(s, 403)
        s, d = self.a("/api/agent/plugin/propose", {"plugin": "price_note", "title": "价格备注", "desc": "记下报价，到时提醒"})
        self.assertEqual(s, 200, d)
        self.assertTrue(any("点「做」" in x[2] for x in self.sent))
        s, d = self.a("/api/agent/plugin/propose", {"plugin": "price_note", "title": "x", "desc": "y"})
        self.assertEqual(s, 409)
        s, d = self.write("manifest.json", "{}")
        self.assertEqual(s, 403, "用户没点「做」不能写")
        s, d = self.a("/api/agent/plugin/propose", {"plugin": "mindmap", "title": "x", "desc": "y"})
        self.assertEqual(s, 400, "不能冒用内置包 id")

        tid = self.task()["id"]
        s, d = self.a("/api/plugin-admin/draft", {"op": "approve", "task": tid})
        self.assertEqual(s, 401, "Agent 令牌不能替用户点「做」")
        self.sent.clear()
        s, d = self.http("POST", "/api/plugin-admin/draft", {"op": "approve", "task": tid})
        self.assertEqual((s, d["ok"]), (200, True), d)
        self.assertTrue(any(x[1] == "user" and "开工" in x[2] for x in self.sent), "以用户身份叫 Agent 开工")

        # 路径限制
        for bad in ("plugins_draft/price_note/../../auth.json", "plugins/price_note/plugin.py", "plugins_draft/other/a.py",
                    "plugins_draft/price_note/run.sh", "plugins_draft/price_note/__pycache__/x.py", "data/x.json"):
            s, d = self.a("/api/agent/fs/write", {"path": bad, "content": "x"})
            self.assertEqual(s, 403, bad)
        s, d = self.write("big.txt", "x" * (pd.FILE_MAX + 1))
        self.assertEqual(s, 413)

        self.assertEqual(self.write("manifest.json", json.dumps(MANIFEST, ensure_ascii=False))[0], 200)
        self.assertEqual(self.write("plugin.py", "def handle(ctx, name, args):\n    raise ValueError('oops')\n")[0], 200)
        s, d = self.a("/api/agent/plugin/ready", {"plugin": "price_note", "summary": "x"})
        self.assertEqual(s, 409, "没测过不能交")
        s, d = self.a("/api/agent/exec", {"plugin": "price_note", "capability": "save", "args": {"price": 6300}})
        self.assertEqual(s, 200)
        self.assertFalse(d["ok"])
        self.assertIn("oops", d["error"])
        self.assertTrue(any("traceback" in x for x in d["logs"]))

        self.assertEqual(self.write("plugin.py", CODE)[0], 200)
        self.sent.clear()
        s, d = self.a("/api/agent/exec", {"plugin": "price_note", "capability": "save", "args": {"price": 6300}})
        self.assertTrue(d["ok"], d)
        self.assertEqual(d["result"]["data"], 6300)
        self.assertEqual(d["notify"], ["价格记下了：6300"])
        self.assertEqual(self.sent, [], "试跑不真发消息")
        self.assertTrue(any("saved" in x for x in d["logs"]))
        self.assertTrue(os.path.isfile(os.path.join(ph.BASE, "data", "plugins_draft", "price_note", "store.json")))
        self.assertFalse(os.path.exists(os.path.join(ph.BASE, "data", "plugins", "price_note")), "试跑数据不进正式目录")
        s, d = self.a("/api/agent/exec", {"plugin": "price_note", "capability": "price_note.show", "args": {"x": 1}})
        self.assertEqual(d["stage"], "params", "schema 里没有的参数挡掉")
        s, d = self.a("/api/agent/exec", {"plugin": "price_note", "capability": "show", "args": {}})
        self.assertTrue(d["ok"])
        s, d = self.a("/api/agent/exec", {"plugin": "price_note", "capability": "save", "args": {"price": "abc"}})
        self.assertEqual(d["stage"], "params")

        s, d = self.a("/api/agent/plugin/ready", {"plugin": "price_note", "summary": "能记价格、看价格"})
        self.assertEqual(s, 200, d)
        self.assertEqual(self.task()["status"], "ready")
        # 交付后又改：退回开发中，要重新测
        self.write("README.md", "说明")
        t = self.task()
        self.assertEqual(t["status"], "approved")
        self.assertEqual(self.a("/api/agent/plugin/ready", {"plugin": "price_note"})[0], 409)
        self.a("/api/agent/exec", {"plugin": "price_note", "capability": "show", "args": {}})
        self.assertEqual(self.a("/api/agent/plugin/ready", {"plugin": "price_note", "summary": "ok"})[0], 200)
        self.assertIn("README.md", [f["path"] for f in self.task()["files"]])

        # Agent 读文件：草稿、文档可以，密钥不行
        s, d = self.a("/api/agent/fs/read?path=plugins_draft/price_note/plugin.py")
        self.assertEqual((s, d["content"]), (200, CODE))
        s, d = self.a("/api/agent/fs/read?path=docs/PLUGIN_DEV.md")
        self.assertEqual(s, 200)
        for bad in ("auth.json", "plugins_draft/../auth.json", "data/plugin_drafts.json"):
            s, d = self.a("/api/agent/fs/read?path=" + bad)
            self.assertEqual(s, 403, bad)
        s, d = self.a("/api/agent/fs/list?path=plugins_draft/price_note")
        self.assertIn("plugin.py", [e["name"] for e in d["entries"]])
        s, d = self.a("/api/agent/capabilities")
        self.assertTrue(d["ok"])
        self.assertIn("work_records", d["ctx_data"])

        # 用户点「启用」
        s, d = self.http("POST", "/api/plugin-admin/draft", {"op": "enable", "task": tid})
        self.assertEqual((s, d["ok"]), (200, True), d)
        self.assertTrue(os.path.isfile(os.path.join(ph.BASE, "plugins", "price_note", "plugin.py")))
        p = next(x for x in d["plugins"] if x["id"] == "price_note")
        self.assertEqual(p["status"], "on")
        s, d = self.http("POST", "/api/plugins/price_note/show", {"args": {}})
        self.assertEqual((s, d.get("data")), (200, None), "正式数据从空开始，不带试跑数据")
        self.assertIsNone(self.task(), "已上线的任务不在待办列表里")
        s, d = self.write("plugin.py", CODE)
        self.assertEqual(s, 403, "上线后草稿锁上，要改得重新提议")

        # 升级：新任务先拷一份上线版本进草稿
        s, d = self.a("/api/agent/plugin/propose", {"plugin": "price_note", "title": "价格备注 v2", "desc": "加个历史"})
        self.assertEqual(s, 200)
        tid2 = self.task()["id"]
        self.http("POST", "/api/plugin-admin/draft", {"op": "cancel", "task": tid2})
        self.assertIsNone(self.task())


    def test_z_tools_cards_rollback(self):
        """接着 test_flow：Agent 调用户插件能力（read 直接调；write / high 撤销不了，每次进待确认——2026-12-02 二期，原来 write 要授权）、聊天卡片按钮、版本回滚。用真实聊天存储（chat/ 已 gitignore）。"""
        pd.chat_append, pd.chat_conv_ok, pd.chat_card_done = wchat.chat_append, wchat.chat_conv_ok, wchat.chat_card_done
        conv = self.aid
        box = os.path.join(ph.BASE, "plugins", "danger_box")
        os.makedirs(box)
        with open(os.path.join(box, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump({"id": "danger_box", "name": "危险盒子", "version": "1.0.0", "api_version": 2, "desc": "测试",
                       "provides": [{"name": "danger_box.peek", "desc": "看", "mode": "read"},
                                    {"name": "danger_box.put", "desc": "放", "mode": "write", "schema": {"v": {"type": "string", "required": True}}},
                                    {"name": "danger_box.wipe", "desc": "清空", "mode": "write", "risk": "high"}]}, f, ensure_ascii=False)
        with open(os.path.join(box, "plugin.py"), "w", encoding="utf-8") as f:
            f.write("def handle(ctx, name, args):\n"
                    "    if name == 'danger_box.put': ctx.store.set('v', args['v'])\n"
                    "    if name == 'danger_box.wipe': ctx.store.delete('v')\n"
                    "    return {'ok': True, 'data': ctx.store.get('v')}\n")
        s, d = self.http("POST", "/api/plugin-admin/enable", {"id": "danger_box"})
        self.assertTrue(d["ok"], d)

        s, d = self.a("/api/agent/plugins/tools")
        t = {(x["plugin"], x["action"]): x for x in d["tools"]}
        self.assertTrue(t[("danger_box", "peek")]["allowed"])
        self.assertTrue(t[("danger_box", "put")]["allowed"])          # 2026-12-02 二期：没有授权这一步了
        self.assertTrue(t[("danger_box", "put")]["needs_confirm"])     # 用户插件的 write 撤销不了：每次问
        self.assertEqual(self.a("/api/agent/plugins/call", {"plugin": "danger_box", "action": "peek"})[0], 200)
        s, d = self.a("/api/agent/plugins/call", {"plugin": "danger_box", "action": "put", "params": {"v": "x"}, "conv": conv})
        self.assertEqual(s, 202, "用户插件的 write 能力：进待确认，用户允许才执行")
        grant = {"op": "grant", "caller": "agent:*", "capability": "danger_box.put"}
        self.assertEqual(self.a("/api/capabilities/grants", grant)[0], 401, "Agent 碰不到浏览器接口")
        self.assertEqual(self.http("POST", "/api/capabilities/grants", grant)[0], 410, "授权接口已停用")
        self.assertEqual(self.http("POST", "/api/plugin-admin/agent_write", {"id": "danger_box", "on": True})[0], 404,
                         "旧的「允许 Agent 写入」接口已删除")
        s, d2 = self.http("POST", "/api/agent-confirm/decide", {"id": d["confirm_id"], "op": "approve"})   # 工作台弹窗点「允许这一次」
        self.assertEqual((s, d2["status"]), (200, "done"), d2)
        c = self.a("/api/agent/plugins/confirm?id=" + d["confirm_id"])[1]["confirm"]
        self.assertEqual((c["status"], c["result"]["data"]), ("done", "x"))
        card = [m for m in wchat.chat_load(conv) if (m.get("card") or {}).get("ref") == d["confirm_id"]][0]
        self.assertEqual(card["card"]["done"], "已执行", "弹窗处理后，会话里的后备卡片跟着标上")
        self.assertEqual(self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"})[0], 409, "卡片不能再点")

        # 高风险：发确认卡片，用户点了才执行
        s, d = self.a("/api/agent/plugins/call", {"plugin": "danger_box", "action": "wipe", "conv": conv})
        self.assertEqual(s, 202)
        cid = d["confirm_id"]
        card = [m for m in wchat.chat_load(conv) if (m.get("card") or {}).get("ref") == cid][0]
        self.assertEqual(self.a("/api/agent/plugins/confirm?id=" + cid)[1]["confirm"]["status"], "pending")
        s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "bogus"})
        self.assertEqual(s, 400)
        s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"},
                         headers={"Origin": None, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(s, 403, "跨站且没有 Origin 的聊天卡片请求必须拒绝")
        s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"},
                         headers={"X-WB": None})
        self.assertEqual(s, 403, "聊天卡片请求必须带 X-WB: 1")
        s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"})
        self.assertEqual((s, d["card"]["done"]), (200, "已执行"), d)
        c = self.a("/api/agent/plugins/confirm?id=" + cid)[1]["confirm"]
        self.assertEqual((c["status"], c["result"]["data"]), ("done", None))
        self.assertEqual(self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"})[0], 409, "不能点两次")
        self.assertTrue(any(m.get("from") == "user" and "执行结果" in (m.get("text") or "") for m in wchat.chat_load(conv)))
        # 拒绝；等待期间关掉开关
        s, d = self.a("/api/agent/plugins/call", {"plugin": "danger_box", "action": "wipe", "conv": conv})
        card = [m for m in wchat.chat_load(conv) if (m.get("card") or {}).get("ref") == d["confirm_id"]][0]
        self.assertEqual(self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "deny"})[1]["card"]["done"], "已拒绝")
        s, d = self.a("/api/agent/plugins/call", {"plugin": "danger_box", "action": "wipe", "conv": conv})
        card = [m for m in wchat.chat_load(conv) if (m.get("card") or {}).get("ref") == d["confirm_id"]][0]
        from wbcore import agent_confirm as _ac
        real = _ac._now
        _ac._now = lambda: real() + _ac.TTL + 1      # 10 分钟没人处理：视为拒绝
        try:
            s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"})
        finally:
            _ac._now = real
        # 409：和「已处理过的再点」同一个码——超时 = 已经被处理（视为拒绝），只认第一个结果（agent_confirm.decide）
        self.assertEqual((s, d["card"]["done"]), (409, "已超时（视为拒绝）"), "超时了就不执行")
        self.assertEqual(self.a("/api/agent/data?name=work_records")[0], 200)
        self.assertEqual(self.a("/api/agent/data?name=nope")[0], 404)

        # 草稿卡片：在聊天里点「做」「启用」；升级后回滚
        s, d = self.a("/api/agent/plugin/propose", {"plugin": "price_note", "title": "价格备注 v2", "desc": "升级", "conv": conv})
        self.assertEqual(s, 200, d)
        card = [m for m in wchat.chat_load(conv) if (m.get("card") or {}).get("ref") == d["task"]["id"]][-1]
        s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "approve"})
        self.assertEqual(d["card"]["done"], "已同意开工", d)
        s, d = self.a("/api/agent/fs/read?path=plugins_draft/price_note/manifest.json")
        self.assertEqual(s, 200, "升级时先拷上线版本进草稿")
        m2 = dict(MANIFEST, version="0.2.0")
        self.write("manifest.json", json.dumps(m2, ensure_ascii=False))
        self.assertTrue(self.a("/api/agent/exec", {"plugin": "price_note", "capability": "show", "args": {}})[1]["ok"])
        s, d = self.a("/api/agent/plugin/ready", {"plugin": "price_note", "summary": "v2", "conv": conv})
        tid = self.task()["id"]
        card = [m for m in wchat.chat_load(conv) if (m.get("card") or {}).get("ref") == tid][-1]
        self.assertIn("enable", [b[0] for b in card["card"]["buttons"]])
        s, d = self.http("POST", "/api/plugin-admin/draft", {"op": "enable", "task": tid})
        self.assertTrue(d["ok"], d)
        card = [m for m in wchat.chat_load(conv) if m["id"] == card["id"]][0]
        self.assertEqual(card["card"].get("done"), "已启用", "插件页点了，聊天里的卡片也收起")
        s, d = self.http("POST", "/api/chat/card", {"conv": conv, "id": card["id"], "op": "enable"})
        self.assertEqual(s, 409, "已处理的卡片再点不重复执行")
        s, d = self.http("GET", "/api/plugin-admin/list")
        p = next(x for x in d["plugins"] if x["id"] == "price_note")
        self.assertEqual((p["version"], p["status"]), ("0.2.0", "on"))
        self.assertEqual(p["versions"][0]["version"], "0.1.0")
        s, d = self.http("POST", "/api/plugin-admin/rollback", {"id": "price_note", "version": p["versions"][0]["name"]})
        self.assertTrue(d["ok"], d)
        p = next(x for x in d["plugins"] if x["id"] == "price_note")
        self.assertEqual((p["version"], p["status"], len(p["versions"])), ("0.1.0", "on", 2))
        self.assertEqual(self.http("POST", "/api/plugin-admin/rollback", {"id": "price_note", "version": "../x"})[0], 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
