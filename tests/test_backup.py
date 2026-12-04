"""一键备份与恢复（wbcore/backup.py，/api/backup/*，设置页「备份与恢复」）。

python3 -m unittest -v tests.test_backup
（浏览器用例需要 Playwright + /usr/bin/chromium，没有就跳过；截图写 /tmp/bk-*.png）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit
import hashlib
import http.client
import io
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import ThreadingHTTPServer

_STATE = tempfile.mkdtemp(prefix="wb-backup-test-")
os.environ["WB_STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)
import app  # noqa: E402
from wbcore import backup, chat, mindmap, todos, work_records, auth, webpush  # noqa: E402
from wbcore.plugins import capabilities as caps  # noqa: E402
from wbcore.plugins import host  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

S = lambda *p: os.path.join(_STATE, *p)  # noqa: E731


def _w(rel, data, mode=0o600):
    p = S(*rel.split("/"))
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb" if isinstance(data, bytes) else "w", **({} if isinstance(data, bytes) else {"encoding": "utf-8"})) as f:
        f.write(data if isinstance(data, (bytes, str)) else json.dumps(data, ensure_ascii=False))
    os.chmod(p, mode)
    return p


def _r(rel):
    with open(S(*rel.split("/")), encoding="utf-8") as f:
        return json.load(f)


PLUGIN_MANIFEST = {"id": "bk_demo", "name": "备份演示", "desc": "测试用", "version": "1.0.0", "api_version": 2,
                   "settings": [{"name": "token", "type": "secret"}, {"name": "city", "type": "text"}],
                   "backup": {"exclude": ["cache/"], "secret": ["oauth.json"]}}


def _seed():
    """一套「有内容」的状态。"""
    ext.set_enabled("mindmap", True)
    from tests import install_ext_demo   # 扩展包目录（<状态根>/packs_ext）里放一个示例扩展包，测它归「插件」类
    if not os.path.isdir(S("packs_ext", "ext_demo")):
        install_ext_demo(S("packs_ext"))
    chat.agent_tokens()
    mid, _ = mindmap.mindmap_create("项目规划")
    mindmap.mindmap_save(dict(mindmap.mindmap_load(), title="主导图A"))
    for t in ("买文具", "回访客户"):
        todos.todo_save({"title": t, "due_date": "2026-12-03"})
    work_records.work_records_save({"work_date": "2026-11-30", "content": "拜访华东客户", "customer_project": "华东"})
    chat.chat_append("muse", "user", "你好，备份测试")
    _w("chat/uploads/a1b2.png", b"\x89PNG fake image")
    _w("chat/agents.json", [{"id": "muse", "name": "muse"}, {"id": "muse-2", "name": "二号"}])
    _w("avatar-muse.png", b"\x89PNG avatar")
    _w("plugins/bk_demo/manifest.json", PLUGIN_MANIFEST)
    _w("data/plugins/bk_demo/settings.json", {"token": "PLUGIN-SECRET-123", "city": "上海"})
    _w("data/plugins/bk_demo/store.json", {"n": 1})
    _w("data/plugins/bk_demo/oauth.json", {"refresh": "PLUGIN-OAUTH"})
    _w("data/plugins/bk_demo/cache/big.bin", b"x" * 100)
    _w("data/plugins/bk_demo/run.log", "log line")
    _w("data/music/sources.json", {"version": 1, "active": "jf1", "names": {},
                                   "sources": [{"id": "jf1", "type": "jellyfin", "name": "家里", "url": "https://jf.example",
                                                "username": "me", "password": "MUSIC-PW", "api_key": "MUSIC-KEY"}]})
    _w("data/music/netease.json", {"jf1": {"cookie": "NETEASE-COOKIE"}})
    _w("data/push_vapid.json", {"d": "VAPID-PRIV", "pub": "x"})
    _w("data/countdowns.json", {"hidden": [], "items": [{"name": "年会", "date": "2027-01-20"}]})
    _w("data/files/blobs/f1", b"F" * 2048)
    _w("data/files/tmp/up.part", b"partial")
    _w("sessions.json", {"sess-x": 4000000000})
    _w("cache/demo.json", {"x": 1})
    _w("qweather_key", "QWEATHER-KEY-SECRET\n")
    _w("data/backups/old-junk.zip", b"junk")
    os.symlink("/etc/hostname", S("data", "mindmaps", "evil.json"))
    return mid


def _zip_names(path):
    with zipfile.ZipFile(path) as zf:
        return set(n[6:] for n in zf.namelist() if n.startswith("files/")), json.loads(zf.read("manifest.json"))


def _create(**kw):
    return backup.run_sync(lambda p: backup.create(**kw))


def _path(r):
    return os.path.join(backup.backups_dir(), r["name"])


def _clear_backups():
    os.makedirs(backup.backups_dir(), exist_ok=True)
    for n in os.listdir(backup.backups_dir()):
        p = os.path.join(backup.backups_dir(), n)
        if os.path.isdir(p):
            shutil.rmtree(p, True)
        elif n != "old-junk.zip":
            os.remove(p)


def _make_zip(path, files, man_extra=None, raw_entries=None, symlink=None):
    """手工做一个备份包：files = {rel: bytes}；raw_entries = [(zip 内名字, bytes)] 不进清单。"""
    entries = [{"path": rel, "cat": "x", "size": len(b), "sha256": hashlib.sha256(b).hexdigest(), "mtime": 0}
               for rel, b in files.items()]
    man = {"format": backup.FORMAT, "version": 1, "created_ts": int(time.time()), "trigger": "manual", "files": entries,
           "categories": {}}
    man.update(man_extra or {})
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, b in files.items():
            zf.writestr("files/" + rel, b)
        for nm, b in raw_entries or ():
            zf.writestr(nm, b)
        if symlink:
            zi = zipfile.ZipInfo("files/" + symlink[0])
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, symlink[1])
        zf.writestr("manifest.json", json.dumps(man))
    return path


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.AUTH["is_default"] = False
        cls.token = "backup-test-session"
        app._SESSIONS[cls.token] = 4_000_000_000
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def req(self, method, path, body=None, auth=True, xwb=True, headers=None, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        h = dict(headers or {})
        if auth:
            h["Cookie"] = "wb_sess=" + self.token
        if xwb:
            h["X-WB"] = "1"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=data, headers=h)
        r = conn.getresponse()
        b = r.read()
        conn.close()
        if raw:
            return r.status, b, r
        try:
            return r.status, json.loads(b.decode("utf-8"))
        except ValueError:
            return r.status, b

    def wait_job(self, t=60):
        end = time.time() + t
        while time.time() < end:
            j = backup.job()
            if j.get("state") != "running":
                return j
            time.sleep(0.05)
        self.fail("后台任务超时")


class BackupPackTest(_Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.mid = _seed()

    def setUp(self):
        _clear_backups()

    def test_default_contents_and_exclusions(self):
        r = _create()
        p = _path(r)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(backup.backups_dir()).st_mode), 0o700)
        names, man = _zip_names(p)
        for rel in ("data/mindmaps/main.json", "data/mindmaps/%s.json" % self.mid, "todos.json", "work_records.json",
                    "chat/history/muse.json", "chat/uploads/a1b2.png", "chat/agents.json", "avatar-muse.png",
                    "plugins/bk_demo/manifest.json", "data/plugins/bk_demo/settings.json", "data/plugins/bk_demo/store.json",
                    "data/music/sources.json", "data/countdowns.json", "workbench.json", "data/plugins_state.json"):
            self.assertIn(rel, names)
        for rel in ("sessions.json", "auth.json", "agent_tokens.json", "qweather_key", "data/music/netease.json",
                    "data/push_vapid.json", "data/plugins/bk_demo/oauth.json", "data/plugins/bk_demo/cache/big.bin",
                    "data/plugins/bk_demo/run.log", "cache/demo.json", "todos.lock", "data/files/blobs/f1",
                    "data/files/tmp/up.part", "data/backups/old-junk.zip", "data/mindmaps/evil.json"):
            self.assertNotIn(rel, names)
        self.assertFalse([n for n in names if n.endswith(".lock")])
        # manifest：版本、时间、提交号、每个文件的 sha256 / 大小都对
        self.assertEqual((man["format"], man["version"]), ("workbench-backup", 1))
        self.assertTrue(man["created"] and man["created_ts"])
        self.assertIn("commit", man["app"])
        self.assertFalse(man["include_secrets"])
        with zipfile.ZipFile(p) as zf:
            for f in man["files"]:
                b = zf.read("files/" + f["path"])
                self.assertEqual((len(b), hashlib.sha256(b).hexdigest()), (f["size"], f["sha256"]), f["path"])
        # 字段级密钥去掉了，其他字段还在
        with zipfile.ZipFile(p) as zf:
            src = json.loads(zf.read("files/data/music/sources.json"))
            ps = json.loads(zf.read("files/data/plugins/bk_demo/settings.json"))
            blob = b"".join(zf.read(n) for n in zf.namelist())
        self.assertNotIn("password", src["sources"][0])
        self.assertNotIn("api_key", src["sources"][0])
        self.assertEqual(src["sources"][0]["url"], "https://jf.example")
        self.assertEqual(ps, {"city": "上海"})
        for secret in (b"PLUGIN-SECRET-123", b"MUSIC-PW", b"MUSIC-KEY", b"VAPID-PRIV", b"QWEATHER-KEY", b"NETEASE-COOKIE",
                       auth.AUTH["hash"].encode()):
            self.assertNotIn(secret, blob)
        self.assertEqual(sorted(man["sanitized"]), ["data/music/sources.json", "data/plugins/bk_demo/settings.json"])
        cats = {c["id"]: c for c in r["categories"]}
        self.assertEqual(cats["mindmap"]["items"], 2)
        self.assertEqual(cats["todos"]["items"], len(todos.todos_load()))
        self.assertEqual(cats["chat"]["items"], 1)
        self.assertEqual(cats["agents"]["items"], 2)
        # 1 个用户插件 + 扩展包目录里的扩展包（_seed 放了示例扩展包；packs_ext/ 也归「插件」类）
        from wbcore.plugins import packs_ext as _pe
        self.assertEqual(cats["plugins"]["items"], 1 + len(_pe.ext_pack_ids()))
        self.assertTrue(any(n.startswith("packs_ext/") for n in names))
        self.assertNotIn("files", cats)
        self.assertNotIn("secrets", cats)

    def test_include_secrets_and_files(self):
        r = _create(include_secrets=True, include_files=True)
        names, man = _zip_names(_path(r))
        for rel in ("auth.json", "agent_tokens.json", "qweather_key", "data/music/netease.json", "data/push_vapid.json",
                    "data/plugins/bk_demo/oauth.json", "data/files/blobs/f1"):
            self.assertIn(rel, names)
        self.assertNotIn("sessions.json", names)
        self.assertNotIn("data/files/tmp/up.part", names)
        self.assertTrue(man["include_secrets"] and man["include_files"])
        self.assertEqual(man["sanitized"], [])
        with zipfile.ZipFile(_path(r)) as zf:
            self.assertEqual(json.loads(zf.read("files/data/plugins/bk_demo/settings.json"))["token"], "PLUGIN-SECRET-123")

    def test_size_limit_and_disk_check(self):
        orig = backup.settings
        backup.settings = lambda: dict(orig(), max_mb=0)
        try:
            with self.assertRaises(backup.BackupError) as cm:
                _create()
            self.assertEqual(cm.exception.code, 413)
        finally:
            backup.settings = orig
        orig_free = backup.disk_free
        backup.disk_free = lambda path=None: 10
        try:
            with self.assertRaises(backup.BackupError) as cm:
                _create()
            self.assertEqual(cm.exception.code, 507)
        finally:
            backup.disk_free = orig_free
        self.assertFalse([n for n in os.listdir(backup.backups_dir()) if n.endswith(".part") or n.startswith(".work-")])

    def test_list_delete_download_http(self):
        r = _create()
        st, d = self.req("GET", "/api/backup/overview")
        self.assertEqual(st, 200)
        self.assertEqual([b["name"] for b in d["backups"]], [r["name"]])
        self.assertEqual({c["id"] for c in d["categories"]}, set(backup.CAT_IDS))
        self.assertEqual(d["settings"]["auto"]["keep"], 7)
        self.assertEqual(d["settings"]["auto"]["freq"], "daily")
        st, body, resp = self.req("GET", "/api/backup/download?name=" + r["name"], xwb=False, raw=True)
        self.assertEqual(st, 200)
        self.assertEqual(resp.getheader("Content-Type"), "application/zip")
        self.assertIn("attachment", resp.getheader("Content-Disposition"))
        with open(_path(r), "rb") as f:
            self.assertEqual(body, f.read())
        st, _ = self.req("GET", "/api/backup/download?name=../../auth.json", xwb=False)
        self.assertEqual(st, 404)
        st, d = self.req("POST", "/api/backup/delete", {"name": r["name"]})
        self.assertEqual(st, 200)
        self.assertEqual(d["backups"], [])
        st, _ = self.req("POST", "/api/backup/delete", {"name": "../x.zip"})
        self.assertEqual(st, 400)

    def test_create_via_http_job(self):
        st, d = self.req("POST", "/api/backup/create", {"categories": ["mindmap", "todos"]})
        self.assertEqual(st, 202, d)
        j = self.wait_job()
        self.assertEqual(j["state"], "done", j)
        names, _ = _zip_names(_path(j["result"]))
        self.assertTrue(all(n.startswith("data/mindmap") or n == "todos.json" or n.startswith("data/calendar") for n in names), names)
        st, d = self.req("POST", "/api/backup/create", {"categories": ["nope"]})
        self.assertEqual(st, 202)
        self.assertEqual(self.wait_job()["state"], "error")


class BackupValidateTest(_Base):
    def setUp(self):
        _clear_backups()
        self.tmp = tempfile.mkdtemp(prefix="bk-zip-")

    def tearDown(self):
        shutil.rmtree(self.tmp, True)

    def bad(self, path, word):
        with self.assertRaises(backup.BackupError) as cm:
            backup.inspect(path)
        self.assertIn(word, str(cm.exception))

    def test_sha256_mismatch(self):
        r = _create()
        src = _path(r)
        dst = os.path.join(self.tmp, "tampered.zip")
        with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w") as zo:
            for it in zi.infolist():
                b = zi.read(it)
                if it.filename == "files/todos.json":
                    b = b.replace(b"\xe4\xb9\xb0", b"\xe5\x8d\x96")   # 改一个字，长度不变
                zo.writestr(it, b)
        self.bad(dst, "sha256")

    def test_unsafe_entries(self):
        good = {"todos.json": b"[]"}
        cases = [
            ("slip.zip", dict(good, **{"../evil.json": b"x"}), "不安全"),
            ("abs.zip", dict(good, **{"/etc/evil": b"x"}), "不安全"),
            ("back.zip", dict(good, **{"data\\evil.json": b"x"}), "不安全"),
            ("drive.zip", dict(good, **{"C:/evil.json": b"x"}), "不安全"),
        ]
        for name, files, word in cases:
            self.bad(_make_zip(os.path.join(self.tmp, name), files), word)
        # 包里有清单里没有的条目、zip 内路径穿越
        self.bad(_make_zip(os.path.join(self.tmp, "extra.zip"), good, raw_entries=[("files/../../x", b"x")]), "不安全")
        self.bad(_make_zip(os.path.join(self.tmp, "extra2.zip"), good, raw_entries=[("files/work_records.json", b"[]")]), "不在清单")
        self.bad(_make_zip(os.path.join(self.tmp, "outside.zip"), good, raw_entries=[("evil.sh", b"x")]), "不安全")
        # 符号链接
        self.bad(_make_zip(os.path.join(self.tmp, "link.zip"), good, symlink=("data/mindmaps/x.json", "/etc/passwd")), "符号链接")
        # 没有 manifest / 不是 zip / 版本更新
        with zipfile.ZipFile(os.path.join(self.tmp, "nomani.zip"), "w") as zf:
            zf.writestr("files/todos.json", b"[]")
        self.bad(os.path.join(self.tmp, "nomani.zip"), "manifest")
        with open(os.path.join(self.tmp, "notzip.zip"), "wb") as f:
            f.write(b"hello")
        self.bad(os.path.join(self.tmp, "notzip.zip"), "zip")
        self.bad(_make_zip(os.path.join(self.tmp, "new.zip"), good, {"version": 99}), "更新版本")
        self.bad(_make_zip(os.path.join(self.tmp, "fmt.zip"), good, {"format": "other"}), "不是工作台")

    def test_zip_bomb(self):
        big = b"\0" * (30 * 1024 * 1024)
        self.bad(_make_zip(os.path.join(self.tmp, "bomb.zip"), {"chat/uploads/z.bin": big}), "炸弹")
        # 解压后总大小超上限
        orig = backup.settings
        backup.settings = lambda: dict(orig(), max_mb=1)
        try:
            self.bad(_make_zip(os.path.join(self.tmp, "tot.zip"), {"chat/uploads/r.bin": os.urandom(2 * 1024 * 1024)}), "上限")
        finally:
            backup.settings = orig
        # 头里写的大小比实际小（解压出来比清单大）
        p = _make_zip(os.path.join(self.tmp, "lie.zip"), {"todos.json": b"[1,2,3]"})
        with self.assertRaises(backup.BackupError) as cm:
            with zipfile.ZipFile(p) as zf:
                backup._verify_entry(zf, "files/todos.json", {"size": 3, "sha256": "0" * 64})
        self.assertIn("比清单写的大", str(cm.exception))

    def test_unknown_and_never_paths_are_skipped(self):
        p = _make_zip(os.path.join(self.tmp, "unk.zip"), {"todos.json": b"[]", "sessions.json": b'{"evil":4000000000}',
                                                        "data/backups/x.zip": b"x", "random/thing.txt": b"x"})
        info = backup.inspect(p)
        self.assertEqual(info["skipped_count"], 3)
        self.assertEqual([c["id"] for c in info["categories"]], ["todos"])
        before = open(S("sessions.json"), "rb").read() if os.path.exists(S("sessions.json")) else None
        backup.run_sync(lambda pr: backup.restore(p, ["todos"]))
        after = open(S("sessions.json"), "rb").read() if os.path.exists(S("sessions.json")) else None
        self.assertEqual(before, after)
        self.assertFalse(os.path.exists(S("random", "thing.txt")))


class BackupRestoreTest(_Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not os.path.exists(S("plugins", "bk_demo")):
            _seed()

    def setUp(self):
        _clear_backups()

    def test_partial_restore_pre_backup_and_readable(self):
        ext.set_enabled("mindmap", True)
        mindmap.mindmap_save(dict(mindmap.mindmap_load(), title="主导图A"))
        r = _create()
        # 改动：导图标题、加待办、聊天多一条
        mindmap.mindmap_save(dict(mindmap.mindmap_load(), title="改过的导图"))
        todos.todo_save({"title": "恢复后应该还在（只恢复导图）"})
        chat.chat_append("muse", "user", "备份之后的消息")
        res = backup.run_sync(lambda pr: backup.restore(_path(r), ["mindmap", "chat"]))
        self.assertEqual(res["restored"], ["mindmap", "chat"])
        self.assertFalse(res["restart"])
        # 导图回来了，HTTP 读得到
        st, d = self.req("GET", "/api/mindmap?id=main")
        self.assertEqual(st, 200, d)
        self.assertEqual(d["map"]["title"], "主导图A")
        st, d = self.req("GET", "/api/mindmap/list")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(d["maps"]), 2)
        # 待办没选：保持改动后的
        titles = [t["title"] for t in todos.todos_load()]
        self.assertIn("恢复后应该还在（只恢复导图）", titles)
        st, d = self.req("GET", "/api/todos?month=2026-12")
        self.assertEqual(st, 200)
        # 聊天回到备份时
        texts = [m.get("text") for m in chat.chat_load("muse")]
        self.assertIn("你好，备份测试", texts)
        self.assertNotIn("备份之后的消息", texts)
        st, d = self.req("GET", "/api/chat/messages?agent=muse")
        self.assertEqual(st, 200)
        # 恢复前自动备份：含改动后的状态和密钥
        pre = res["pre_backup"]
        self.assertIn("pre-restore", pre)
        names, man = _zip_names(os.path.join(backup.backups_dir(), pre))
        self.assertTrue(man["include_secrets"])
        self.assertIn("auth.json", names)
        with zipfile.ZipFile(os.path.join(backup.backups_dir(), pre)) as zf:
            self.assertIn("改过的导图".encode("utf-8"), zf.read("files/data/mindmaps/main.json"))
            self.assertIn("备份之后的消息".encode("utf-8"), zf.read("files/chat/history/muse.json"))
        # 恢复后的文件 0600，暂存目录清掉了
        self.assertEqual(stat.S_IMODE(os.stat(S("data", "mindmaps", "main.json")).st_mode), 0o600)
        self.assertFalse([n for n in os.listdir(backup.backups_dir()) if n.startswith((".restore-", ".work-"))])

    def test_restore_replaces_whole_category(self):
        r = _create()
        extra, _ = mindmap.mindmap_create("备份之后新建的")
        backup.run_sync(lambda pr: backup.restore(_path(r), ["mindmap"]))
        self.assertNotIn(extra, [m["id"] for m in mindmap.mindmap_list()])

    def test_secrets_kept_when_backup_has_none(self):
        r = _create()   # 不含密钥
        old_hash = auth.AUTH["hash"]
        tok = _r("agent_tokens.json")
        # 现在这台机器换了密钥
        _w("data/plugins/bk_demo/settings.json", {"token": "NEW-MACHINE-TOKEN", "city": "北京"})
        src = _r("data/music/sources.json")
        src["sources"][0]["password"] = "NEW-MUSIC-PW"
        _w("data/music/sources.json", src)
        res = backup.run_sync(lambda pr: backup.restore(_path(r), ["plugins", "settings"]))
        self.assertEqual(res["restored"], ["plugins", "settings"])
        ps = _r("data/plugins/bk_demo/settings.json")
        self.assertEqual(ps, {"city": "上海", "token": "NEW-MACHINE-TOKEN"})   # 非密钥回到备份，密钥保留当前
        src = _r("data/music/sources.json")
        self.assertEqual(src["sources"][0]["password"], "NEW-MUSIC-PW")
        self.assertEqual(auth.AUTH["hash"], old_hash)
        self.assertEqual(_r("agent_tokens.json"), tok)
        self.assertTrue(os.path.exists(S("data", "plugins", "bk_demo", "oauth.json")))   # 插件声明的密钥文件没被移走

    def test_restore_with_secrets_reloads_auth(self):
        r = _create(include_secrets=True)
        before = dict(auth.AUTH)
        auth.set_password("另一个口令-123456")
        app._SESSIONS[self.token] = 4_000_000_000   # set_password 会清会话
        self.assertNotEqual(auth.AUTH["hash"], before["hash"])
        backup.run_sync(lambda pr: backup.restore(_path(r), ["secrets"]))
        self.assertEqual(auth.AUTH["hash"], before["hash"])
        auth.AUTH["is_default"] = False   # 种子里的 auth.json 是首次启动的默认口令；别让后面的用例被跳去改口令

    def test_old_format_mindmap_migrates(self):
        legacy = mindmap._default_map()
        legacy["title"] = "旧版单份导图"
        p = _make_zip(os.path.join(tempfile.mkdtemp(), "old.zip"), {"data/mindmap.json": json.dumps(legacy).encode()},
                      {"app": {"commit": "0196044"}, "categories": {"mindmap": {"items": 1}}})
        info = backup.inspect(p)
        self.assertEqual([c["id"] for c in info["categories"]], ["mindmap"])
        backup.run_sync(lambda pr: backup.restore(p, ["mindmap"]))
        self.assertTrue(os.path.exists(S("data", "mindmaps", "main.json")))
        self.assertFalse(os.path.exists(S("data", "mindmap.json")))
        self.assertTrue([n for n in os.listdir(S("data")) if n.startswith("mindmap.json.migrated")])
        self.assertEqual(mindmap.mindmap_load()["title"], "旧版单份导图")
        self.assertEqual([m["id"] for m in mindmap.mindmap_list() if m["id"] != "evil"], ["main"])   # evil 是种子里的符号链接，恢复不碰

    def test_plugins_reload_without_restart(self):
        host.start()
        ok, msg = host.enable("bk_demo")
        self.assertTrue(ok, msg)
        r = _create()
        host.disable("bk_demo")
        shutil.rmtree(S("plugins", "bk_demo"))
        host.scan()
        self.assertEqual(host.plugin_status("bk_demo"), "missing")
        res = backup.run_sync(lambda pr: backup.restore(_path(r), ["plugins"]))
        self.assertFalse(res["restart"])
        self.assertEqual(host.plugin_status("bk_demo"), "on")

    def test_agents_list_reload(self):
        r = _create()
        _w("chat/agents.json", [{"id": "solo", "name": "独苗"}])
        chat.CHAT_AGENTS[:] = chat.agents_load()
        backup.run_sync(lambda pr: backup.restore(_path(r), ["agents"]))
        self.assertEqual([a[0] for a in chat.CHAT_AGENTS], ["muse", "muse-2"])
        self.assertIn("muse-2", chat.agent_tokens())

    def test_restore_failure_rolls_back_category(self):
        r = _create()
        mindmap.mindmap_save(dict(mindmap.mindmap_load(), title="失败时保持这个"))
        orig = os.rename
        calls = {"n": 0}

        def flaky(a, b):
            if "/new/" in a and "mindmaps" in a:
                calls["n"] += 1
                raise OSError("模拟磁盘出错")
            return orig(a, b)
        backup.os.rename = flaky
        try:
            with self.assertRaises(backup.BackupError) as cm:
                backup.run_sync(lambda pr: backup.restore(_path(r), ["mindmap"]))
        finally:
            backup.os.rename = orig
        self.assertIn("已撤销", str(cm.exception))
        self.assertEqual(mindmap.mindmap_load()["title"], "失败时保持这个")


class BackupScheduleTest(_Base):
    def setUp(self):
        _clear_backups()
        try:
            os.remove(backup._state_file())
        except FileNotFoundError:
            pass

    def _at(self, ts_str):
        return time.mktime(time.strptime(ts_str, "%Y-%m-%d %H:%M"))

    def test_daily_schedule_catch_up_once_and_retention(self):
        backup.save_settings({"auto": {"enabled": True, "freq": "daily", "time": "03:30", "keep": 2}})
        armed = backup.settings()["armed_at"]
        self.assertIsNone(backup.due_slot(armed + 60))   # 刚设好：之前的时刻不算错过
        # 停机三天后启动：只补最近错过的那一次
        t = armed + 3 * 86400 + 3600
        n1 = backup.tick(t)
        self.assertIsNotNone(n1)
        self.assertIsNone(backup.tick(t + 60))
        self.assertIsNone(backup.tick(t + 3600))
        st = backup._load_state()
        self.assertEqual(st["last_ok"]["name"], n1)
        # 再过几天，每天一次；保留 2 份自动备份，手动的不删
        manual = _create()["name"]
        names = [n1]
        for d in (1, 2, 3):
            got = backup.tick(t + d * 86400)
            self.assertIsNotNone(got)
            names.append(got)
        autos = [b["name"] for b in backup.list_backups() if b["trigger"] == "auto"]
        self.assertEqual(autos, names[-2:][::-1])
        self.assertIn(manual, [b["name"] for b in backup.list_backups()])

    def test_weekly_slot(self):
        backup.save_settings({"auto": {"enabled": True, "freq": "weekly", "weekday": 2, "time": "22:00", "keep": 3}})
        a = backup.settings()["auto"]
        s = backup._slot_fix(backup._slot(self._at("2026-12-04 10:00"), a), a)   # 周五
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(s)), "2026-12-02 22:00")   # 周三
        s = backup._slot_fix(backup._slot(self._at("2026-12-02 21:59"), a), a)
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(s)), "2026-11-25 22:00")

    def test_disabled_never_runs(self):
        backup.save_settings({"auto": {"enabled": False}})
        self.assertIsNone(backup.tick(time.time() + 10 * 86400))

    def test_failure_recorded_and_pushed(self):
        backup.save_settings({"auto": {"enabled": True, "time": "03:30", "push_on_fail": True}})
        armed = backup.settings()["armed_at"]
        sent = []
        orig_create, orig_send = backup.create, webpush.send
        backup.create = lambda *a, **k: (_ for _ in ()).throw(backup.BackupError("磁盘满了（模拟）", 507))
        webpush.send = lambda *a, **k: sent.append(a)
        try:
            self.assertIsNone(backup.tick(armed + 2 * 86400))
        finally:
            backup.create, webpush.send = orig_create, orig_send
        st, d = self.req("GET", "/api/backup/overview")
        self.assertEqual(st, 200, d)
        self.assertIn("磁盘满了", d["state"]["last_error"]["msg"])
        self.assertEqual(sent[0][0], "自动备份失败")
        self.assertIsNone(backup.tick(armed + 2 * 86400 + 60))   # 失败的那次也不反复重试

    def test_settings_validation(self):
        for bad in ({"auto": {"time": "25:00"}}, {"auto": {"keep": 0}}, {"auto": {"keep": 999}}, {"auto": {"freq": "hourly"}},
                    {"auto": {"enabled": "yes"}}, {"max_mb": 1}):
            st, d = self.req("POST", "/api/backup/settings", bad)
            self.assertEqual(st, 400, bad)
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"keep": 10, "time": "02:05"}})
        self.assertEqual(st, 200)
        self.assertEqual((d["settings"]["auto"]["keep"], d["settings"]["auto"]["time"]), (10, "02:05"))
        self.assertEqual(stat.S_IMODE(os.stat(backup._settings_file()).st_mode), 0o600)


class BackupAutoCatsTest(_Base):
    """2026-12-04 自动备份自选类别：backup_settings.json 的 auto.categories / auto.known。"""
    DEFAULTS = ["mindmap", "todos", "countdown", "records", "notes", "chat", "agents", "plugins", "settings"]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        chat.agent_tokens()
        todos.todo_save({"title": "自选类别待办"})
        work_records.work_records_save({"work_date": "2026-12-04", "content": "自选类别记录", "customer_project": "x"})
        _w("data/countdowns.json", {"hidden": [], "items": [{"name": "年会", "date": "2027-01-20"}]})
        _w("data/files/blobs/ac1", b"A" * 64)

    def setUp(self):
        _clear_backups()
        backup._save_state({})
        if os.path.exists(backup._settings_file()):
            os.remove(backup._settings_file())

    def tearDown(self):
        if os.path.exists(backup._settings_file()):
            os.remove(backup._settings_file())
        backup._save_state({})

    def _tick(self):
        armed = backup.settings()["armed_at"] or int(time.time())
        name = backup.tick(armed + 2 * 86400)
        self.assertIsNotNone(name, backup._load_state().get("last_error"))
        names, man = _zip_names(os.path.join(backup.backups_dir(), name))
        return names, man

    def test_legacy_settings_unchanged(self):
        # 旧文件：没有 categories 字段 → 默认类全备 + 原 include_files / include_secrets
        _w("data/backup_settings.json", {"auto": {"enabled": True, "time": "03:30", "include_files": True}, "armed_at": int(time.time())})
        a = backup.settings()["auto"]
        self.assertNotIn("categories", a)
        self.assertNotIn("known", a)
        self.assertEqual(backup.auto_categories(a), self.DEFAULTS + ["files"])
        st, d = self.req("GET", "/api/backup/overview")
        self.assertEqual(d["settings"]["auto_categories"], self.DEFAULTS + ["files"])
        names, man = self._tick()
        self.assertEqual(list(man["categories"]), self.DEFAULTS + ["files"])
        self.assertTrue(man["include_files"])
        self.assertFalse(man["include_secrets"])
        self.assertIn("data/files/blobs/ac1", names)
        self.assertNotIn("agent_tokens.json", names)
        # 和改之前的调用方式生成的一样（同样的类别）
        ref = _create(include_files=True)
        self.assertEqual(list(_zip_names(_path(ref))[1]["categories"]), list(man["categories"]))
        # 旧客户端只改两个勾：仍然是旧行为，不会凭空生成 categories
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"include_files": False, "include_secrets": True}})
        self.assertEqual(st, 200, d)
        self.assertNotIn("categories", d["settings"]["auto"])
        self.assertEqual(backup.auto_categories(), self.DEFAULTS + ["secrets"])
        self.assertNotIn("categories", _r("data/backup_settings.json")["auto"])

    def test_subset_only_these(self):
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"enabled": True, "categories": ["countdown", "todos"]}})
        self.assertEqual(st, 200, d)
        a = d["settings"]["auto"]
        self.assertEqual(a["categories"], ["todos", "countdown"])          # 按登记顺序
        self.assertEqual((a["include_files"], a["include_secrets"]), (False, False))
        f = _r("data/backup_settings.json")["auto"]
        self.assertEqual(f["categories"], ["todos", "countdown"])
        self.assertEqual(f["known"], backup.category_ids())
        self.assertEqual(stat.S_IMODE(os.stat(backup._settings_file()).st_mode), 0o600)
        st, ov = self.req("GET", "/api/backup/overview")
        self.assertEqual(ov["settings"]["auto_categories"], ["todos", "countdown"])
        names, man = self._tick()
        self.assertEqual(list(man["categories"]), ["todos", "countdown"])
        self.assertIn("todos.json", names)
        self.assertIn("data/countdowns.json", names)
        for rel in ("work_records.json", "workbench.json", "data/backup_settings.json", "agent_tokens.json", "data/files/blobs/ac1"):
            self.assertNotIn(rel, names)
        # 改别的字段不动已选类别
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"keep": 4}})
        self.assertEqual(d["settings"]["auto"]["categories"], ["todos", "countdown"])

    def test_files_and_secrets_via_categories(self):
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": ["todos", "secrets", "files"], "include_secrets": False}})
        self.assertEqual(st, 200, d)
        a = d["settings"]["auto"]
        self.assertEqual(a["categories"], ["todos", "files", "secrets"])   # categories 优先，两个勾跟着它
        self.assertEqual((a["include_files"], a["include_secrets"]), (True, True))
        names, man = self._tick()
        self.assertIn("agent_tokens.json", names)
        self.assertIn("data/files/blobs/ac1", names)
        self.assertTrue(man["include_secrets"])
        # 旧客户端只发 include_secrets=False：从已选类别里去掉密钥
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"include_secrets": False}})
        self.assertEqual(d["settings"]["auto"]["categories"], ["todos", "files"])
        self.assertFalse(d["settings"]["auto"]["include_secrets"])
        # 手改文件让 include_* 和 categories 打架：按 categories
        f = _r("data/backup_settings.json")
        f["auto"]["include_secrets"] = True
        _w("data/backup_settings.json", f)
        self.assertFalse(backup.settings()["auto"]["include_secrets"])
        # categories: null 回到旧行为
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": None}})
        self.assertEqual(st, 200, d)
        self.assertNotIn("categories", d["settings"]["auto"])
        self.assertNotIn("known", _r("data/backup_settings.json")["auto"])
        self.assertEqual(backup.auto_categories(), self.DEFAULTS + ["files"])

    def test_unknown_ids_dropped_and_validation(self):
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": ["todos", "evil", "../auth.json", "TODOS", "todos"]}})
        self.assertEqual(st, 200, d)
        self.assertEqual(d["settings"]["auto"]["categories"], ["todos"])
        for bad in ({"auto": {"categories": "todos"}}, {"auto": {"categories": [1, 2]}}, {"auto": {"categories": [{"id": "todos"}]}},
                    {"auto": {"categories": ["x" * 65]}}, {"auto": {"categories": ["todos"] * 65}}):
            st, d = self.req("POST", "/api/backup/settings", bad)
            self.assertEqual(st, 400, bad)
        self.assertEqual(backup.settings()["auto"]["categories"], ["todos"])   # 失败不改文件
        # 文件里手写了未知 id：读的时候丢掉
        f = _r("data/backup_settings.json")
        f["auto"]["categories"] = ["evil", "countdown", 3]
        f["auto"]["known"] = ["evil", "../x", 5] + backup.category_ids()
        _w("data/backup_settings.json", f)
        a = backup.settings()["auto"]
        self.assertEqual(a["categories"], ["countdown"])
        self.assertNotIn("../x", a["known"])
        self.assertNotIn(5, a["known"])
        self.assertEqual(backup.auto_categories(a), ["countdown"])

    def test_none_checked_400(self):
        for cats in ([], ["evil", "nope"]):
            st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": cats}})
            self.assertEqual(st, 400, cats)
            self.assertIn("至少选一项", d["msg"])
        self.assertFalse(os.path.exists(backup._settings_file()))
        # 已选只有密钥，旧客户端再去掉密钥 → 也是全空
        self.req("POST", "/api/backup/settings", {"auto": {"categories": ["secrets"]}})
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"include_secrets": False}})
        self.assertEqual(st, 400)
        self.assertIn("至少选一项", d["msg"])
        self.assertEqual(backup.settings()["auto"]["categories"], ["secrets"])

    def test_new_category_policy(self):
        st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": ["todos"]}})
        self.assertEqual(st, 200, d)
        _w("data/ac_new.json", {"x": 1})
        _w("data/ac_big.json", {"y": 2})
        new = [{"id": "acnew", "label": "新类别", "unit": "项", "desc": "测试用新类别", "paths": ["data/ac_new.json"]},
               {"id": "acbig", "label": "新大类", "unit": "项", "desc": "默认不备的新类别", "default": False, "paths": ["data/ac_big.json"]}]
        old_cats, old_ids = backup.CATEGORIES, backup.CAT_IDS
        backup.CATEGORIES = old_cats + new
        backup.CAT_IDS = [c["id"] for c in backup.CATEGORIES]
        try:
            # 保存之后才登记的 default 类自动包含；新的非 default 类、当时没勾的旧类不包含
            self.assertEqual(backup.auto_categories(), ["todos", "acnew"])
            st, ov = self.req("GET", "/api/backup/overview")
            self.assertEqual(ov["settings"]["auto_categories"], ["todos", "acnew"])
            names, man = self._tick()
            self.assertEqual(list(man["categories"]), ["todos", "acnew"])
            self.assertIn("data/ac_new.json", names)
            self.assertNotIn("data/ac_big.json", names)
            # 用户再保存一次、不勾新类别：快照更新，之后不再自动加
            st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": ["todos"]}})
            self.assertIn("acnew", _r("data/backup_settings.json")["auto"]["known"])
            self.assertEqual(backup.auto_categories(), ["todos"])
            # 新类别 id 可以勾
            st, d = self.req("POST", "/api/backup/settings", {"auto": {"categories": ["acbig"]}})
            self.assertEqual(d["settings"]["auto"]["categories"], ["acbig"])
        finally:
            backup.CATEGORIES, backup.CAT_IDS = old_cats, old_ids
        # 类别后来又没了：读时丢掉，只剩空 → tick 报错记录，不退回全备
        self.assertEqual(backup.settings()["auto"]["categories"], [])
        backup._save_state({})
        armed = backup.settings()["armed_at"]
        self.assertIsNone(backup.tick(armed + 2 * 86400))
        self.assertIn("重新勾选", backup._load_state()["last_error"]["msg"])

    def test_agent_list_shows_auto_categories(self):
        self.req("POST", "/api/backup/settings", {"auto": {"categories": ["todos", "notes"]}})
        code, out = caps.call("agent:muse", "backup.list", {})
        self.assertEqual(code, 200, out)
        self.assertEqual(out["auto_categories"], ["todos", "notes"])

    def test_js_es5_and_escaping(self):
        with open(os.path.join(str(REPO_ROOT), "static", "backup.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertNotRegex(js, r"=>|\blet\b|\bconst\b|`", "ES5")
        self.assertIn('data-ac="\' + W.escAttr(c.id)', js)
        self.assertNotIn("+ c.id +", js)


class BackupHttpTest(_Base):
    def setUp(self):
        _clear_backups()

    def test_permissions(self):
        st, _ = self.req("GET", "/api/backup/overview", auth=False)
        self.assertEqual(st, 401)
        st, _ = self.req("GET", "/api/backup/overview", xwb=False)
        self.assertEqual(st, 403)
        st, _ = self.req("GET", "/api/backup/download?name=wb-backup-20261130-000000-manual.zip", auth=False, xwb=False)
        self.assertEqual(st, 401)
        for path, body in (("/api/backup/create", {}), ("/api/backup/delete", {"name": "x"}),
                           ("/api/backup/settings", {}), ("/api/backup/upload/init", {"size": 10}),
                           ("/api/backup/restore", {"confirm": True})):
            st, _ = self.req("POST", path, body, auth=False)
            self.assertEqual(st, 401, path)
            st, _ = self.req("POST", path, body, xwb=False)
            self.assertEqual(st, 403, path)
            st, _ = self.req("POST", path, body, headers={"Origin": "https://evil.example"})
            self.assertEqual(st, 403, path)
            st, _ = self.req("POST", path, body, headers={"Sec-Fetch-Site": "cross-site"})
            self.assertEqual(st, 403, path)
        st, d = self.req("POST", "/api/backup/restore", {"source": {"name": "x"}, "categories": ["todos"]})
        self.assertEqual(st, 400)
        self.assertIn("确认", d["msg"])

    def test_upload_preview_restore_flow(self):
        todos.todo_save({"title": "上传恢复前的待办"})
        r = _create()
        data = open(_path(r), "rb").read()
        todos.todo_save({"title": "上传恢复后应消失"})
        st, d = self.req("POST", "/api/backup/upload/init", {"name": "b.zip", "size": len(data)})
        self.assertEqual(st, 200, d)
        uid = d["uid"]
        st, d = self.req("POST", "/api/backup/upload/chunk?uid=%s&offset=5" % uid, data[:10],
                         headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(st, 409)
        half = len(data) // 2
        st, d = self.req("POST", "/api/backup/upload/chunk?uid=%s&offset=0" % uid, data[:half],
                         headers={"Content-Type": "application/octet-stream"})
        self.assertEqual((st, d["received"], d["done"]), (200, half, False))
        st, d = self.req("POST", "/api/backup/upload/chunk?uid=%s&offset=%d" % (uid, half), data[half:],
                         headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(st, 200, d)
        self.assertTrue(d["done"])
        j = self.wait_job()
        self.assertEqual(j["state"], "done", j)
        prev = j["result"]
        self.assertEqual(prev["source"], {"upload": uid})
        self.assertIn("todos", [c["id"] for c in prev["categories"]])
        self.assertFalse(prev["include_secrets"])
        st, d = self.req("POST", "/api/backup/restore", {"source": {"upload": uid}, "categories": ["todos"], "confirm": True})
        self.assertEqual(st, 202, d)
        j = self.wait_job()
        self.assertEqual(j["state"], "done", j)
        titles = [t["title"] for t in todos.todos_load()]
        self.assertIn("上传恢复前的待办", titles)
        self.assertNotIn("上传恢复后应消失", titles)
        self.assertIsNone(backup.upload_file(uid))   # 用完的上传删掉了
        # 上传太大 / 空
        st, _ = self.req("POST", "/api/backup/upload/init", {"name": "x.zip", "size": 0})
        self.assertEqual(st, 400)
        st, _ = self.req("POST", "/api/backup/upload/init", {"name": "x.zip", "size": 10 ** 13})
        self.assertEqual(st, 413)

    def test_tampered_upload_rejected(self):
        r = _create()
        data = bytearray(open(_path(r), "rb").read())
        st, d = self.req("POST", "/api/backup/upload/init", {"name": "b.zip", "size": len(data)})
        uid = d["uid"]
        data[60] ^= 0xFF   # 弄坏第一个条目的内容
        st, d = self.req("POST", "/api/backup/upload/chunk?uid=%s&offset=0" % uid, bytes(data),
                         headers={"Content-Type": "application/octet-stream"})
        j = self.wait_job()
        self.assertEqual(j["state"], "error")
        self.assertTrue("sha256" in j["msg"] or "读不出来" in j["msg"], j["msg"])
        st, d = self.req("POST", "/api/backup/restore", {"source": {"upload": uid}, "categories": ["todos"], "confirm": True})
        j = self.wait_job()
        self.assertEqual(j["state"], "error")

    def test_inspect_history_entry(self):
        r = _create()
        st, d = self.req("POST", "/api/backup/inspect", {"name": r["name"]})
        self.assertEqual(st, 202)
        j = self.wait_job()
        self.assertEqual(j["state"], "done")
        self.assertEqual(j["result"]["source"], {"name": r["name"]})

    def test_agent_capabilities(self):
        _create()
        code, out = caps.call("agent:muse", "backup.list", {})
        self.assertEqual(code, 200, out)
        self.assertEqual(len(out["backups"]), 1)
        # 2026-12-02 二期：不用授权；备份撤销不了，Agent 每次调都进待确认，用户「允许这一次」才生成（原来没授权 403、授权后直接跑）
        code, out = caps.call("agent:muse", "backup.create", {})
        self.assertEqual(code, 202, out)
        from wbcore import agent_confirm
        code, res = agent_confirm.decide(out["confirm_id"], "approve")
        self.assertEqual((code, res["status"]), (200, "done"), res)
        j = self.wait_job()
        self.assertEqual(j["state"], "done", j)
        self.assertEqual(j["result"]["trigger"], "agent")
        self.assertFalse(j["result"]["include_secrets"])
        code, out = caps.call("agent:muse", "backup.create", {})
        self.assertEqual(code, 202, out)
        self.assertEqual(agent_confirm.decide(out["confirm_id"], "deny")[1]["status"], "denied")
        self.assertIsNone(caps.get("backup.restore"))   # 恢复不开放给 Agent
        code, out = caps.call("pack:notes", "backup.create", {})
        self.assertEqual((code, out["error"]), (403, "cross_write"))

    def test_settings_page_has_card(self):
        st, html = self.req("GET", "/?mode=settings&_wb_player_frame=1", xwb=False)
        self.assertEqual(st, 200)
        html = html.decode("utf-8") if isinstance(html, bytes) else html
        self.assertIn('id="bk-card"', html)
        self.assertIn("/static/backup.js?v=20261204bk5", html)
        self.assertIn("/static/backup.css?v=20261204bk5", html)
        for p in ("/static/backup.js", "/static/backup.css"):
            st, body, _ = self.req("GET", p + "?v=20261204bk5", auth=False, xwb=False, raw=True)
            self.assertEqual(st, 200, p)


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BackupBrowserTest(_Base):
    def setUp(self):
        _clear_backups()
        self.pw = sync_playwright().start()
        self.br = self.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    def tearDown(self):
        try:
            self.br.close()
        finally:
            self.pw.stop()
            if os.path.exists(backup._settings_file()):   # 用例中途失败也不把自动备份设置留给后面的用例
                os.remove(backup._settings_file())

    def _page(self, w, h, mobile=False):
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1, accept_downloads=True)
        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:%d/?mode=settings" % self.server.server_port, wait_until="load")
        page.wait_for_selector("#wbPlayerFrame")
        frame = None
        for _ in range(100):
            frame = next((f for f in page.frames if f != page.main_frame and "mode=settings" in f.url), None)
            if frame:
                break
            page.wait_for_timeout(100)
        frame.wait_for_selector("#bk-card [data-bk=now]")
        return page, frame, errors

    def _flow(self, w, h, mobile, tag):
        todos.todo_save({"title": "浏览器备份前"})
        page, frame, errors = self._page(w, h, mobile)
        self.assertTrue(frame.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth + 1"))
        frame.click("#bk-card [data-bk=now]")
        frame.wait_for_selector(".bk-modal.open .bk-box input[data-cat=mindmap]")
        page.wait_for_timeout(500)
        frame.check(".bk-box input[data-cat=secrets]")
        self.assertTrue(frame.is_visible("#bkSecWarn"))
        frame.uncheck(".bk-box input[data-cat=secrets]")
        page.screenshot(path="/tmp/bk-%s-create.png" % tag)
        if mobile:   # 底部「开始备份」在可视区里（手机底栏之上，滚动弹窗可达）
            frame.locator(".bk-box [data-bk=go-create]").scroll_into_view_if_needed()
            bb = frame.evaluate("() => document.querySelector('.bk-box [data-bk=go-create]').getBoundingClientRect().bottom")
            self.assertLessEqual(bb, h - 60)
        with page.expect_download(timeout=30000) as dl:
            frame.click(".bk-box [data-bk=go-create]")
        d = dl.value
        self.assertRegex(d.suggested_filename, r"wb-backup-\d{8}-\d{6}-manual")
        saved = os.path.join(tempfile.mkdtemp(), d.suggested_filename)
        d.save_as(saved)
        frame.wait_for_selector(".bk-box .bk-done")
        names, man = _zip_names(saved)
        self.assertIn("todos.json", names)
        self.assertNotIn("auth.json", names)
        frame.click(".bk-box [data-bk=close]")
        page.wait_for_timeout(600)
        frame.wait_for_selector("#bk-card .bk-row")
        page.screenshot(path="/tmp/bk-%s-card.png" % tag, full_page=False)
        # 改一下，再上传刚下载的文件恢复
        todos.todo_save({"title": "浏览器恢复后应消失"})
        frame.set_input_files("#bkFile", saved)
        frame.wait_for_selector(".bk-box input[data-rc=todos]", timeout=30000)
        page.wait_for_timeout(500)
        self.assertTrue(frame.evaluate("() => { var b=document.querySelector('.bk-box'); return b.scrollWidth <= b.clientWidth + 1; }"))
        geo = frame.evaluate("""() => { var b=document.querySelector('.bk-box'), r=b.getBoundingClientRect();
            var m=getComputedStyle(b).backgroundColor.match(/[\\d.]+/g)||[]; return {l:r.left, r:r.right, w:innerWidth, a:m.length>3?+m[3]:1}; }""")
        self.assertGreaterEqual(geo["l"], 0)
        self.assertLessEqual(geo["r"], geo["w"])
        self.assertGreaterEqual(geo["a"], 0.9)   # 毛玻璃下弹窗也几乎不透明
        page.screenshot(path="/tmp/bk-%s-preview.png" % tag)
        frame.click(".bk-box [data-bk=confirm]")
        frame.wait_for_selector(".bk-box #bkAck")
        self.assertTrue(frame.is_disabled(".bk-box [data-bk=do-restore]"))
        frame.check(".bk-box #bkAck")
        page.screenshot(path="/tmp/bk-%s-confirm.png" % tag)
        frame.click(".bk-box [data-bk=do-restore]")
        frame.wait_for_selector(".bk-box .bk-done", timeout=30000)
        txt = frame.inner_text(".bk-box")
        self.assertIn("恢复好了", txt)
        self.assertIn("pre-restore", txt)
        page.screenshot(path="/tmp/bk-%s-done.png" % tag)
        titles = [t["title"] for t in todos.todos_load()]
        self.assertIn("浏览器备份前", titles)
        self.assertNotIn("浏览器恢复后应消失", titles)
        frame.click(".bk-box [data-bk=close]")
        page.wait_for_timeout(600)
        # 自动备份设置弹窗：改成每周三、保留 5 份
        frame.click("#bk-card [data-bk=auto]")
        frame.wait_for_selector(".bk-modal.open #baKeep")
        frame.select_option("#baFreq", "weekly")
        self.assertTrue(frame.is_visible("#baWd"))
        frame.select_option("#baWd", "2")
        frame.fill("#baKeep", "5")
        page.wait_for_timeout(400)
        page.screenshot(path="/tmp/bk-%s-auto.png" % tag)
        frame.click(".bk-box [data-bk=save-auto]")
        frame.wait_for_function("() => /每周三/.test(document.querySelector('#bk-card .bk-auto-t').textContent)")
        a = backup.settings()["auto"]
        self.assertEqual((a["freq"], a["weekday"], a["keep"]), ("weekly", 2, 5))
        self._auto_cats(page, frame, w, h, mobile, tag)
        backup.save_settings({"auto": {"freq": "daily", "keep": 7, "categories": None, "include_secrets": False}})
        self.assertFalse(errors, errors)

    def _auto_cats(self, page, frame, w, h, mobile, tag):
        """2026-12-04 自动备份自选类别：弹窗列出每个类别，勾选保存，卡片摘要跟着变。"""
        frame.wait_for_function("() => !document.querySelector('.bk-modal.open')")
        txt = frame.inner_text("#bk-card .bk-auto-t")
        self.assertIn("备份 9/11 类", txt)                    # 旧设置：默认 9 类（快传、密钥不备）
        self.assertNotIn("不备", txt)
        frame.click("#bk-card [data-bk=auto]")
        frame.wait_for_selector(".bk-modal.open input[data-ac=mindmap]")
        page.wait_for_timeout(500)
        ids = frame.eval_on_selector_all(".bk-box input[data-ac]", "els => els.map(function (e) { return [e.getAttribute('data-ac'), e.checked]; })")
        self.assertEqual([i for i, _ in ids], backup.CAT_IDS)
        self.assertEqual([i for i, c in ids if c], BackupAutoCatsTest.DEFAULTS)
        self.assertFalse(frame.is_visible("#baSecWarn"))
        self.assertIn("bk-sec", frame.get_attribute(".bk-box label:has(#baSec)", "class"))
        frame.uncheck(".bk-box input[data-ac=chat]")
        frame.uncheck(".bk-box input[data-ac=plugins]")
        frame.check(".bk-box #baSec")
        self.assertTrue(frame.is_visible("#baSecWarn"))
        geo = frame.evaluate("""() => { var b=document.querySelector('.bk-box'), r=b.getBoundingClientRect();
            return {sw:b.scrollWidth, cw:b.clientWidth, l:r.left, r:r.right, t:r.top, b:r.bottom, w:innerWidth, h:innerHeight,
                    doc:document.documentElement.scrollWidth}; }""")
        self.assertLessEqual(geo["sw"], geo["cw"] + 1, geo)
        self.assertGreaterEqual(geo["l"], 0, geo)
        self.assertLessEqual(geo["r"], geo["w"], geo)
        self.assertGreaterEqual(geo["t"], 0, geo)
        self.assertLessEqual(geo["b"], geo["h"], geo)
        self.assertLessEqual(geo["doc"], geo["w"] + 1, geo)
        frame.evaluate("() => { document.querySelector('.bk-box').scrollTop = 0; }")
        page.wait_for_timeout(200)
        page.screenshot(path="/tmp/bk-%s-autocats.png" % tag)
        frame.locator(".bk-box [data-bk=save-auto]").scroll_into_view_if_needed()
        if mobile:
            bb = frame.evaluate("() => document.querySelector('.bk-box [data-bk=save-auto]').getBoundingClientRect().bottom")
            self.assertLessEqual(bb, h - 60)
        page.screenshot(path="/tmp/bk-%s-autocats-foot.png" % tag)
        frame.click(".bk-box [data-bk=save-auto]")
        frame.wait_for_function("() => /不备/.test(document.querySelector('#bk-card .bk-auto-t').textContent)")
        a = backup.settings()["auto"]
        self.assertEqual(a["categories"], ["mindmap", "todos", "countdown", "records", "notes", "agents", "settings", "secrets"])
        self.assertTrue(a["include_secrets"])
        txt = frame.inner_text("#bk-card .bk-auto-t")
        self.assertIn("备份 8/11 类", txt)
        self.assertIn("含密钥", txt)
        self.assertIn("不备：聊天记录、插件", txt)
        self.assertTrue(frame.evaluate("() => { var c=document.getElementById('bk-card'); return c.scrollWidth <= c.clientWidth + 1; }"))
        frame.wait_for_function("() => !document.querySelector('.bk-modal.open')")
        page.wait_for_timeout(700)
        frame.locator("#bk-card .bk-auto").scroll_into_view_if_needed()
        page.screenshot(path="/tmp/bk-%s-autocats-card.png" % tag)
        # 重开：勾选状态读回；全不勾 → 「至少选一项」，不关弹窗、不改设置
        frame.click("#bk-card [data-bk=auto]")
        frame.wait_for_selector(".bk-modal.open input[data-ac=mindmap]")
        page.wait_for_timeout(400)
        self.assertFalse(frame.is_checked(".bk-box input[data-ac=chat]"))
        self.assertTrue(frame.is_checked(".bk-box #baSec"))
        self.assertTrue(frame.is_visible("#baSecWarn"))
        for i in frame.query_selector_all(".bk-box input[data-ac]"):
            i.uncheck()
        frame.click(".bk-box [data-bk=save-auto]")
        frame.wait_for_function("() => /至少选一项/.test(document.getElementById('baMsg').textContent)")
        self.assertTrue(frame.is_visible(".bk-modal.open"))
        self.assertEqual(backup.settings()["auto"]["categories"][-1], "secrets")
        frame.click(".bk-box [data-bk=close]")
        page.wait_for_timeout(500)

    def test_desktop(self):
        self._flow(1280, 860, False, "desktop")

    def test_mobile_390(self):
        self._flow(390, 844, True, "mobile")


if __name__ == "__main__":
    unittest.main()
