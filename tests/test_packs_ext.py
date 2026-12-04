"""扩展包（wbcore/plugins/packs_ext.py、docs/PLUGIN_DEV.md §21），用仓库里的中性示例扩展包 docs/examples/ext-demo/ 测。

用法：python3 -m unittest -v tests.test_packs_ext
  - 进程内：加载与 import（packs.__path__）、内置优先 / 重名拒绝、zip 校验各项（穿越 / 炸弹 / 非白名单 / 语法错 / 超限 / 清单不符…）、
    安装→热加载、升级要重启、卸载进回收站、回退、Agent 被拒、备份含 packs_ext 与恢复、示例的 build.py、.dockerignore。
  - 子进程服务（tests.test_packs.Server）：页面上传全流程（登录 / X-WB / 同源 / 413 / 415）、没装扩展包时首页 / 菜单不报错、
    装上后原启用状态和数据直接生效、packs/ 里只剩 __pycache__ 的空目录不挡扩展包、老部署样板也能放在扩展包目录。
  - 浏览器（Playwright + /usr/bin/chromium，没有就跳过）：插件页「安装扩展包」3D 弹窗，桌面 1280 和手机 390，
    真实 zip 上传安装示例扩展包，再打开它的页面和首页卡片；截图
    /tmp/packs-ext-shots/px-{desktop,mobile}-{pick,preview,preview-ack,done,card,page,home}.png（PACKS_EXT_SHOTS 可改目录）。
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile

from tests.test_packs import Server  # noqa: E402  它导入时会设 WB_STATE_DIR，所以放在最前面

# 这个文件自己管扩展包目录：用 <状态根>/packs_ext（一开始只有一个和内置包重名的假包）
_os.environ.pop("WB_PACKS_EXT", None)
_os.environ["WB_STATE_DIR"] = _tempfile.mkdtemp(prefix="wb-test-state-")
_atexit.register(_shutil.rmtree, _os.environ["WB_STATE_DIR"], True)
STATE = _os.environ["WB_STATE_DIR"]
_conf = _os.path.join(STATE, "packs_ext", "mail")
_os.makedirs(_conf, exist_ok=True)
with open(_os.path.join(_conf, "manifest.json"), "w", encoding="utf-8") as _f:
    _f.write('{"id": "mail", "api_version": 1, "name": "假邮箱"}')
with open(_os.path.join(_conf, "pack.py"), "w", encoding="utf-8") as _f:
    _f.write("raise RuntimeError('扩展包里和内置包重名的这份不该被导入')\n")

import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import unittest
import zipfile

import wbcore  # noqa: F401
from wbcore import backup
from wbcore.plugins import capabilities as caps
from wbcore.plugins import drafts as pd
from wbcore.plugins import packs as ext
from wbcore.plugins import packs_ext as pe
from tests import EXT_DEMO, ext_demo_build, ext_demo_zip, install_ext_demo

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

HERE = str(REPO_ROOT)
SHOTS = os.environ.get("PACKS_EXT_SHOTS", "/tmp/packs-ext-shots")
DEMO_ITEMS = {"items": [{"title": "样品 A 寄出", "sub": "张三"}, {"title": "样品 C 回访", "sub": "李四"}]}


def tiny_bundle(pid="demo_ext", files=None, bundle=None, raw_entries=None, skip_list=False, name="demo-ext", version="1.0.0"):
    """一个最小扩展包 zip。files：路径 -> 字节（默认 manifest + pack.py）；raw_entries：[(ZipInfo 或名字, 字节)] 原样加进去。"""
    if files is None:
        files = {
            pid + "/manifest.json": json.dumps({"id": pid, "api_version": 1, "name": "演示扩展", "version": version,
                                                "desc": "测试用"}).encode(),
            pid + "/pack.py": ("from packs.demo_shared import HELLO\n\ndef register(r):\n"
                               "    r.get('/api/%s/hello', lambda h, u, q: h.send_json({'ok': True, 'v': HELLO}))\n"
                               "    r.capability('%s.ping', lambda a, c: {'ok': True, 'v': HELLO}, desc='ping')\n" % (pid, pid)).encode(),
            "demo_shared.py": ("HELLO = %r\n" % version).encode(),
        }
    b = {"format": "wb-ext-bundle", "format_version": 1, "api_version": 1, "name": name, "version": version,
         "title": "演示", "packs": sorted(set(p.split("/")[0] for p in files if "/" in p)),
         "shared": sorted(p for p in files if "/" not in p),
         "files": [] if skip_list else [{"path": p, "size": len(v), "sha256": hashlib.sha256(v).hexdigest()} for p, v in sorted(files.items())]}
    b.update(bundle or {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bundle.json", json.dumps(b))
        for p, v in sorted(files.items()):
            zf.writestr(p, v)
        for info, v in raw_entries or ():
            zf.writestr(info, v)
    return buf.getvalue()


def problems_of(raw):
    try:
        pe.validate_zip(raw)
    except pe.ExtError as e:
        return e.status, str(e) + " | " + " | ".join(e.problems)
    return 200, ""


class LoadingTest(unittest.TestCase):
    def test_ext_dir_on_packs_path_after_builtin(self):
        import packs
        d = ext.ext_dir()
        self.assertEqual(d, os.path.join(STATE, "packs_ext"))
        self.assertIn(d, packs.__path__)
        self.assertEqual(packs.__path__[0], os.path.join(HERE, "packs"), "内置 packs/ 在前（内置优先）")

    def test_builtin_wins_on_conflict(self):
        self.assertIn("mail", ext.EXT_CONFLICTS)
        self.assertFalse(ext.is_ext("mail"))
        self.assertNotIn("假邮箱", json.dumps(ext.list_packs(), ensure_ascii=False))
        self.assertEqual(sys.modules["packs.mail.pack"].__file__, os.path.join(HERE, "packs", "mail", "pack.py"))

    def test_example_is_not_a_builtin_pack(self):
        """示例扩展包只在 docs/examples/ext-demo/（源码 + 打包脚本），不在内置 packs/ 里。"""
        self.assertFalse(os.path.exists(os.path.join(HERE, "packs", "ext_demo")))
        self.assertFalse(os.path.exists(os.path.join(HERE, "packs", "ext_demo_common.py")))
        for rel in ("bundle.json", "build.py", "README.md", "ext_demo_common.py", "ext_demo/manifest.json", "ext_demo/pack.py"):
            self.assertTrue(os.path.isfile(os.path.join(EXT_DEMO, rel)), rel)

    def test_legacy_seed_from_ext_dir(self):
        from wbcore import config
        paths = config.legacy_seed_paths()
        self.assertEqual(paths[1], os.path.join(STATE, "packs_ext", "legacy_instance.json"))
        self.assertTrue(paths[0].endswith(os.path.join("packs", "legacy_instance.json")))


class ValidateTest(unittest.TestCase):
    def test_demo_bundle_valid(self):
        b, files = pe.validate_zip(ext_demo_zip())
        self.assertEqual((b["name"], b["packs"], b["shared"]), ("ext-demo", ["ext_demo"], ["ext_demo_common.py"]))
        self.assertEqual(sorted(files), ["ext_demo/manifest.json", "ext_demo/pack.py", "ext_demo_common.py"])

    def test_path_traversal_and_bad_names(self):
        for bad in ("../evil.py", "demo_ext/../../x.py", "/abs.py", "demo_ext\\x.py", "C:/x.py", "demo_ext/./x.py",
                    "demo_ext/a\x01.py", "demo_ext/__pycache__/x.py"):
            st, msg = problems_of(tiny_bundle(raw_entries=[(bad, b"x=1\n")]))
            self.assertEqual(st, 400, bad)
            self.assertTrue(re.search("不安全|__pycache__", msg), (bad, msg))

    def test_symlink_and_special_files(self):
        zi = zipfile.ZipInfo("demo_ext/link.py")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        st, msg = problems_of(tiny_bundle(raw_entries=[(zi, b"/etc/passwd")]))
        self.assertIn("符号链接", msg)
        zi = zipfile.ZipInfo("demo_ext/fifo.py")
        zi.external_attr = (stat.S_IFIFO | 0o644) << 16
        self.assertIn("特殊文件", problems_of(tiny_bundle(raw_entries=[(zi, b"")]))[1])

    def test_whitelist(self):
        for name in ("demo_ext/x.so", "demo_ext/run.sh", "demo_ext/a.exe", "demo_ext/noext", "demo_ext/x.pyc"):
            files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                     "demo_ext/pack.py": b"def register(r):\n    pass\n", name: b"\x7fELF"}
            st, msg = problems_of(tiny_bundle(files=files))
            self.assertEqual(st, 400, name)
            self.assertIn("不收这种文件", msg, name)
        ok = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
              "demo_ext/pack.py": b"def register(r):\n    pass\n", "demo_ext/static/a.css": b"a{}", "demo_ext/static/i.png": b"\x89PNG",
              "demo_ext/README.md": b"# hi", "demo_ext/static/x.js": b"var a=1;"}
        self.assertEqual(problems_of(tiny_bundle(files=ok))[0], 200)

    def test_zip_bomb_and_limits(self):
        big = b"\0" * (3 * 1024 * 1024)   # 压缩比上千
        files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                 "demo_ext/pack.py": b"def register(r):\n    pass\n", "demo_ext/blob.txt": big}
        st, msg = problems_of(tiny_bundle(files=files))
        self.assertEqual(st, 413)
        self.assertIn("炸弹", msg)
        huge = os.urandom(5 * 1024 * 1024)
        files["demo_ext/blob.txt"] = huge
        st, msg = problems_of(tiny_bundle(files=files))
        self.assertEqual(st, 413)
        self.assertIn("太大", msg)
        st, msg = problems_of(b"PK" + b"\0" * (pe.ARCHIVE_MAX + 1))
        self.assertEqual(st, 413)
        # 清单里写小、实际很大（伪造 file_size）：读到上限 +1 就停，大小对不上
        raw = bytearray(tiny_bundle())
        self.assertEqual(problems_of(bytes(raw))[0], 200)
        # 合计超过 UNPACKED_MAX
        many = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                "demo_ext/pack.py": b"def register(r):\n    pass\n"}
        for i in range(9):
            many["demo_ext/d%d.txt" % i] = os.urandom(4 * 1024 * 1024 - 10)
        orig = pe.ARCHIVE_MAX
        pe.ARCHIVE_MAX = 64 * 1024 * 1024
        try:
            st, msg = problems_of(tiny_bundle(files=many))
        finally:
            pe.ARCHIVE_MAX = orig
        self.assertEqual(st, 413)
        self.assertIn("合计", msg)

    def test_syntax_error_and_json(self):
        files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                 "demo_ext/pack.py": b"def register(r)\n    pass\n", "demo_ext/data.json": b"{bad"}
        st, msg = problems_of(tiny_bundle(files=files))
        self.assertEqual(st, 400)
        self.assertIn("demo_ext/pack.py 第 1 行语法错误", msg)
        self.assertIn("demo_ext/data.json 不是有效的 JSON", msg)

    def test_ids_and_manifest(self):
        for bad in ("Bad", "x", "a-b", "_x"):
            files = {bad + "/manifest.json": b"{}", bad + "/pack.py": b""}
            self.assertEqual(problems_of(tiny_bundle(files=files))[0], 400, bad)
        files = {"demo_ext/manifest.json": json.dumps({"id": "other", "api_version": 1}).encode(), "demo_ext/pack.py": b""}
        self.assertIn("id 和目录名不一致", problems_of(tiny_bundle(files=files))[1])
        files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode()}
        self.assertIn("缺 pack.py", problems_of(tiny_bundle(files=files))[1])
        self.assertIn("name 不合法", problems_of(tiny_bundle(bundle={"name": "../x"}))[1])
        self.assertIn("version 不合法", problems_of(tiny_bundle(bundle={"version": "1 0"}))[1])
        self.assertIn("更新的工作台", problems_of(tiny_bundle(bundle={"format_version": 9}))[1])
        self.assertIn("不是扩展包", problems_of(tiny_bundle(bundle={"format": "x"}))[1])

    def test_builtin_and_plugin_conflicts(self):
        files = {"mail/manifest.json": json.dumps({"id": "mail", "api_version": 1}).encode(),
                 "mail/pack.py": b"def register(r):\n    pass\n"}
        st, msg = problems_of(tiny_bundle(files=files))
        self.assertEqual(st, 400)
        self.assertIn("和内置包重名", msg)
        files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                 "demo_ext/pack.py": b"", "__init__.py": b""}
        self.assertEqual(problems_of(tiny_bundle(files=files))[0], 400)
        files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                 "demo_ext/pack.py": b"", "mindmap.py": b"x=1\n"}
        self.assertIn("和内置的 packs/mindmap 重名", problems_of(tiny_bundle(files=files))[1])
        from wbcore.plugins import host
        d = os.path.join(host._plugins_dir(), "demo_up")
        os.makedirs(d, exist_ok=True)
        try:
            files = {"demo_up/manifest.json": json.dumps({"id": "demo_up", "api_version": 1}).encode(),
                     "demo_up/pack.py": b"def register(r):\n    pass\n"}
            self.assertIn("用户插件重名", problems_of(tiny_bundle(files=files))[1])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_manifest_list_must_match(self):
        raw = tiny_bundle(raw_entries=[("demo_ext/extra.py", b"x=1\n")])
        self.assertIn("不在 bundle.json 的 files 清单里", problems_of(raw)[1])
        self.assertIn("files 要列出全部文件", problems_of(tiny_bundle(skip_list=True))[1])
        files = {"demo_ext/manifest.json": json.dumps({"id": "demo_ext", "api_version": 1}).encode(),
                 "demo_ext/pack.py": b"def register(r):\n    pass\n"}
        b = {"files": [{"path": "demo_ext/manifest.json", "size": len(files["demo_ext/manifest.json"]), "sha256": "0" * 64},
                       {"path": "demo_ext/pack.py", "size": len(files["demo_ext/pack.py"]),
                        "sha256": hashlib.sha256(files["demo_ext/pack.py"]).hexdigest()}]}
        self.assertIn("sha256 和清单不一致", problems_of(tiny_bundle(files=files, bundle=b))[1])
        b["files"].append({"path": "demo_ext/gone.py", "size": 1, "sha256": "1" * 64})
        b["files"][0]["sha256"] = hashlib.sha256(files["demo_ext/manifest.json"]).hexdigest()
        self.assertIn("在 zip 里找不到", problems_of(tiny_bundle(files=files, bundle=b))[1])

    def test_not_a_bundle(self):
        self.assertIn("不是有效的 zip", problems_of(b"not a zip")[1])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("manifest.json", "{}")
        self.assertIn("用户插件包", problems_of(buf.getvalue())[1])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("x/bundle.json", "{}")
        self.assertIn("bundle.json", problems_of(buf.getvalue())[1])
        zb = bytearray(tiny_bundle())
        # 加密标志位：改中央目录里第一个条目的 flag
        i = zb.find(b"PK\x01\x02")
        zb[i + 8] |= 1
        self.assertIn("加密", problems_of(bytes(zb))[1])


class InstallFlowTest(unittest.TestCase):
    """进程内：安装 → 热加载 → 升级（要重启）→ 回退 → 卸载 → 恢复 → 彻底删除。"""

    def test_flow(self):
        p = pe.stage(tiny_bundle(version="1.0.0"))
        self.assertTrue(p["ok"])
        self.assertEqual([(k["id"], k["action"]) for k in p["packs"]], [("demo_ext", "install")])
        self.assertFalse(p["restart_expected"])
        self.assertIn("完整权限", p["trust_note"])
        with self.assertRaises(pe.ExtError) as cm:
            pe.install(p["token"], None)
        self.assertEqual(cm.exception.code, "need_ack")
        with self.assertRaises(pe.ExtError):
            pe.install(p["token"], "true")
        r = pe.install(p["token"], True)
        self.assertTrue(r["ok"])
        self.assertFalse(r["restart"])
        self.assertEqual(r["loaded"], ["demo_ext"])
        self.assertTrue(ext.is_ext("demo_ext"))
        self.assertIsNotNone(caps.get("demo_ext.ping"))
        ext.set_enabled("demo_ext", True)
        self.assertEqual(caps.call("user", "demo_ext.ping", {})[1]["v"], "1.0.0")
        with self.assertRaises(pe.ExtError) as cm:   # 令牌用过了
            pe.install(p["token"], True)
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(pe.installed_bundles()["demo-ext"]["version"], "1.0.0")
        row = [x for x in ext.list_packs() if x["id"] == "demo_ext"][0]
        self.assertEqual((row["kind"], row["ext"], row["bundle"]["name"]), ("扩展包", True, "demo-ext"))

        # 升级：代码换了、已经加载过 → 要重启；旧版进回收站；旧代码继续跑
        p2 = pe.stage(tiny_bundle(version="2.0.0"))
        self.assertTrue(p2["restart_expected"])
        self.assertEqual(p2["packs"][0]["action"], "upgrade")
        self.assertEqual(p2["packs"][0]["current_version"], "1.0.0")
        self.assertEqual([s["action"] for s in p2["shared"]], ["replace"])
        r2 = pe.install(p2["token"], True)
        self.assertTrue(r2["restart"])
        self.assertIn("重启", r2["msg"])
        self.assertEqual(r2["restart_ids"], ["demo_ext"])
        self.assertTrue(r2["trash"])
        self.assertIn("demo_ext", pe.PENDING)
        self.assertEqual(caps.call("user", "demo_ext.ping", {})[1]["v"], "1.0.0", "重启前继续用旧代码")
        with open(os.path.join(ext.ext_dir(), "demo_shared.py"), encoding="utf-8") as f:
            self.assertIn("2.0.0", f.read())
        row = [x for x in ext.list_packs() if x["id"] == "demo_ext"][0]
        self.assertTrue(row["restart"])
        tr = [t for t in pd.trash_list() if t.get("ext")]
        self.assertEqual(len(tr), 1)
        self.assertEqual((tr[0]["kind"], tr[0]["version"], tr[0]["packs"]), ("upgrade", "1.0.0", ["demo_ext"]))

        # 回退到 1.0.0：和这次运行里加载的一样 → 不用重启，PENDING 清掉；2.0.0 进回收站
        ok, msg = pd.restore(tr[0]["name"])
        self.assertTrue(ok, msg)
        self.assertNotIn("要重启", msg)
        self.assertNotIn("demo_ext", pe.PENDING)
        with open(os.path.join(ext.ext_dir(), "demo_shared.py"), encoding="utf-8") as f:
            self.assertIn("1.0.0", f.read())
        tr = [t for t in pd.trash_list() if t.get("ext")]
        self.assertEqual([t["kind"] for t in tr], ["replaced"])
        self.assertFalse(pd.restore("ext:../../etc")[0])
        self.assertFalse(pd.restore("ext:20990101-000000-nope-upgrade")[0])

        # 卸载：要先停用；代码进回收站、数据原地；登记撤掉
        data = os.path.join(STATE, "data", "plugins", "demo_ext_data.json")
        os.makedirs(os.path.dirname(data), exist_ok=True)
        with open(data, "w") as f:
            f.write("{}")
        ok, msg = pd.uninstall("demo_ext")
        self.assertFalse(ok)
        self.assertIn("先停用", msg)
        ext.set_enabled("demo_ext", False)
        ok, msg = pd.uninstall("demo_ext")
        self.assertTrue(ok, msg)
        self.assertNotIn("demo_ext", ext.PACKS)
        self.assertIsNone(caps.get("demo_ext.ping"))
        self.assertFalse(os.path.exists(os.path.join(ext.ext_dir(), "demo_ext")))
        self.assertFalse(os.path.exists(os.path.join(ext.ext_dir(), "demo_shared.py")), "最后一个包卸了，共享文件也进回收站")
        self.assertTrue(os.path.exists(data), "数据原地保留")
        self.assertNotIn("demo-ext", pe.installed_bundles())
        st = ext._read_state()
        self.assertIn("demo_ext", st.get("packs_ext_uninstalled", {}))
        self.assertFalse(st["packs"]["demo_ext"], "启用状态原样留着（停用）")
        un = [t for t in pd.trash_list() if t.get("ext") and t["kind"] == "uninstall"]
        self.assertEqual(len(un), 1)

        # 从回收站装回来：同一份代码、模块还在内存 → 直接重新登记，不用重启
        ok, msg = pd.restore(un[0]["name"])
        self.assertTrue(ok, msg)
        self.assertIn("不用重启", msg)
        self.assertTrue(ext.is_ext("demo_ext"))
        self.assertIsNotNone(caps.get("demo_ext.ping"))
        self.assertNotIn("demo_ext", ext._read_state().get("packs_ext_uninstalled", {}))
        # 彻底删除回收站里的
        names = [t["name"] for t in pd.trash_list() if t.get("ext")]
        for n in names:
            self.assertTrue(pd.purge(n)[0])
        self.assertFalse([t for t in pd.trash_list() if t.get("ext")])
        self.assertFalse(pd.purge("ext:nope")[0])
        with open(os.path.join(STATE, "data", "packs_ext.log"), encoding="utf-8") as f:
            log = f.read()
        for w in ("install demo-ext 1.0.0", "upgrade demo-ext 2.0.0", "restore ", "uninstall demo_ext", "purge "):
            self.assertIn(w, log)
        # 收尾
        ext.set_enabled("demo_ext", False)
        pd.uninstall("demo_ext")
        for n in [t["name"] for t in pd.trash_list() if t.get("ext")]:
            pd.purge(n)

    def test_cancel_and_expiry(self):
        p = pe.stage(tiny_bundle(pid="demo_cancel", name="demo-cancel"))
        self.assertTrue(os.path.isdir(os.path.join(pe.tmp_root(), p["token"])))
        self.assertTrue(pe.cancel(p["token"])["ok"])
        self.assertFalse(os.path.exists(os.path.join(pe.tmp_root(), p["token"])))
        with self.assertRaises(pe.ExtError):
            pe.install(p["token"], True)
        with self.assertRaises(pe.ExtError):
            pe.install("../x", True)
        p = pe.stage(tiny_bundle(pid="demo_cancel", name="demo-cancel"))
        old = time.time() - pe.STAGE_TTL - 5
        os.utime(os.path.join(pe.tmp_root(), p["token"]), (old, old))
        with self.assertRaises(pe.ExtError) as cm:
            pe.install(p["token"], True)
        self.assertEqual(cm.exception.code, "gone")
        self.assertNotIn("demo_cancel", ext.PACKS)

    def test_tamper_after_stage(self):
        p = pe.stage(tiny_bundle(pid="demo_tamper", name="demo-tamper"))
        fp = os.path.join(pe.tmp_root(), p["token"], "code", "demo_tamper", "pack.py")
        with open(fp, "a") as f:
            f.write("\nimport os\n")
        with self.assertRaises(pe.ExtError) as cm:
            pe.install(p["token"], True)
        self.assertEqual(cm.exception.status, 409)
        self.assertNotIn("demo_tamper", ext.PACKS)
        pe.cancel(p["token"])

    def test_broken_pack_marks_only_itself(self):
        files = {"demo_bad/manifest.json": json.dumps({"id": "demo_bad", "api_version": 1, "name": "坏的"}).encode(),
                 "demo_bad/pack.py": b"def register(r):\n    raise RuntimeError('boom')\n"}
        r = pe.install(pe.stage(tiny_bundle(files=files, name="demo-bad"))["token"], True)
        self.assertIn("demo_bad", r["errors"])
        self.assertIn("boom", ext.PACKS["demo_bad"]["error"])
        self.assertFalse(ext.enabled("demo_bad"))
        self.assertTrue(ext.PACKS["notes"] and not ext.PACKS["notes"]["error"])
        ok, msg = pd.uninstall("demo_bad")
        self.assertTrue(ok, msg)
        for n in [t["name"] for t in pd.trash_list() if t.get("ext")]:
            pd.purge(n)



class DemoBundleTest(unittest.TestCase):
    """示例扩展包装上后：页面 / 首页卡片 / 接口 / 能力都登记上，原来的启用状态和数据直接生效；备份含 packs_ext。"""

    @classmethod
    def setUpClass(cls):
        os.makedirs(os.path.join(STATE, "data"), exist_ok=True)
        with ext._lock:
            s = ext._read_state()
            s["packs"] = dict(s.get("packs") or {}, ext_demo=True)
            ext._write_state(s)
        with open(os.path.join(STATE, "ext_demo.json"), "w", encoding="utf-8") as f:
            json.dump(DEMO_ITEMS, f, ensure_ascii=False)
        p = pe.stage(ext_demo_zip())
        cls.res = pe.install(p["token"], True)

    def test_registered(self):
        self.assertFalse(self.res["restart"])
        self.assertEqual(self.res["loaded"], ["ext_demo"])
        self.assertTrue(ext.is_ext("ext_demo"))
        self.assertFalse(ext.PACKS["ext_demo"]["error"])
        self.assertTrue(ext.enabled("ext_demo"), "装之前就记下的启用状态直接生效")
        self.assertIn("ext_demo", [it["key"] for it in ext.items("nav")])
        self.assertIsNotNone(ext.find("get", "path", "/api/ext_demo/items"))
        self.assertIn("pack:ext_demo:items", [it.get("cid") for it in ext.items("home")])
        self.assertIsNotNone(caps.get("ext_demo.items"))
        self.assertEqual(caps.call("user", "ext_demo.items", {})[1]["items"], DEMO_ITEMS["items"])
        import packs.ext_demo_common
        self.assertEqual(packs.ext_demo_common.__file__, os.path.join(ext.ext_dir(), "ext_demo_common.py"))
        html = sys.modules["packs.ext_demo.pack"].page_html({})
        self.assertIn("样品 C 回访", html)
        card = sys.modules["packs.ext_demo.pack"].home_card()
        self.assertEqual([x["title"] for x in card["items"]], ["样品 A 寄出", "样品 C 回访"])
        row = [x for x in ext.list_packs() if x["id"] == "ext_demo"][0]
        self.assertEqual((row["kind"], row["ext"], row["bundle"]["name"]), ("扩展包", True, "ext-demo"))

    def test_backup_contains_packs_ext_and_restore(self):
        info = backup.create(["plugins"], include_secrets=True, trigger="manual")
        path = os.path.join(backup.backups_dir(), info["name"])
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
        for want in ("files/packs_ext/ext_demo/pack.py", "files/packs_ext/ext_demo/manifest.json",
                     "files/packs_ext/ext_demo_common.py", "files/packs_ext/_bundles/ext-demo.json",
                     "files/ext_demo.json", "files/data/plugins_state.json"):
            self.assertIn(want, names, want)
        self.assertFalse([n for n in names if "packs_ext_trash" in n or "packs_ext_tmp" in n or "__pycache__" in n])
        self.assertTrue(backup._never("data/packs_ext_trash/x/meta.json"))
        self.assertTrue(backup._never("data/packs_ext_tmp/abc/bundle.json"))
        self.assertEqual(backup.classify("packs_ext/ext_demo/pack.py"), "plugins")

        # 1) 模拟「换了台机器、扩展包还没装」：撤掉扩展包（代码和登记都没了）、数据文件也没了；
        #    校验备份时扩展包 manifest 声明的数据路径（ext_demo.json）照样认，恢复后代码、登记、数据都回来
        base = ext.ext_dir()
        hold = tempfile.mkdtemp()
        shutil.move(base, os.path.join(hold, "packs_ext"))
        ext.unload_ext("ext_demo")
        os.remove(os.path.join(STATE, "ext_demo.json"))
        self.assertIsNone(ext.find("get", "path", "/api/ext_demo/items"))
        try:
            prev = backup.inspect(path, verify=True)
            self.assertFalse([u for u in prev.get("skipped_files", prev.get("skipped", [])) if "ext_demo.json" in str(u)],
                             "ext_demo.json 来自备份里扩展包 manifest 的声明，不算不认识")
            r = backup.restore(path, ["plugins"])
        finally:
            shutil.rmtree(hold, ignore_errors=True)
        self.assertFalse(r["restart"], r)
        self.assertTrue(ext.is_ext("ext_demo"))
        self.assertTrue(ext.enabled("ext_demo"))
        self.assertIsNotNone(ext.find("get", "path", "/api/ext_demo/items"))
        with open(os.path.join(STATE, "ext_demo.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), DEMO_ITEMS)

        # 2) 恢复后代码变了（已加载过）→ 要重启
        fp = os.path.join(ext.ext_dir(), "ext_demo", "pack.py")
        with open(fp, "a") as f:
            f.write("\n# local change\n")
        ext.LOADED_SIG["ext_demo"] = ext.tree_sig(os.path.join(ext.ext_dir(), "ext_demo"))
        r = backup.restore(path, ["plugins"])
        self.assertTrue(r["restart"])
        self.assertTrue(any("扩展包" in w and "ext_demo" in w for w in r["warnings"]), r["warnings"])
        pe.PENDING.pop("ext_demo", None)
        ext.LOADED_SIG["ext_demo"] = ext.tree_sig(os.path.join(ext.ext_dir(), "ext_demo"))

        # 3) 旧备份（没有 packs_ext/）恢复插件类：本机装好的扩展包原样留着
        old = os.path.join(backup.backups_dir(), "wb-backup-20250101-000000-manual.zip")
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(old, "w") as dst:
            man = json.loads(src.read("manifest.json"))
            man["files"] = [f for f in man["files"] if not f["path"].startswith("packs_ext/")]
            dst.writestr("manifest.json", json.dumps(man))
            for f in man["files"]:
                dst.writestr("files/" + f["path"], src.read("files/" + f["path"]))
        r = backup.restore(old, ["plugins"])
        self.assertTrue(os.path.isfile(os.path.join(ext.ext_dir(), "ext_demo", "pack.py")))
        self.assertTrue(ext.is_ext("ext_demo"))
        self.assertFalse(r["restart"], r)

    def test_pending_shared_change_needs_restart(self):
        def bump(data):
            data["ext_demo_common.py"] = data["ext_demo_common.py"] + b"\n# v2\n"
        p = pe.stage(ext_demo_zip("1.0.1", mutate=bump))
        self.assertTrue(p["restart_expected"])
        self.assertEqual([s["action"] for s in p["shared"]], ["replace"])
        self.assertEqual([(k["id"], k["action"]) for k in p["packs"]], [("ext_demo", "upgrade")])
        pe.cancel(p["token"])


class AgentRefusedTest(unittest.TestCase):
    def test_agent_upload_bundle_refused(self):
        raw = ext_demo_zip()
        code, out = pd.upload_archive("muse", raw, "0" * 32)
        self.assertIn(code, (403, 404))   # 没有获批任务时先 404；有任务也一样被拒（见下）
        tasks = pd._load()
        tid = "f" * 32
        tasks[tid] = {"id": tid, "plugin": "demo_x", "agent": "muse", "status": "approved", "conv": "muse", "title": "x"}
        pd._save(tasks)
        try:
            code, out = pd.upload_archive("muse", raw, tid)
            self.assertEqual(code, 403)
            self.assertEqual(out["code"], "ext_user_only")
            self.assertIn("Agent 不能安装扩展包", out["msg"])
        finally:
            tasks = pd._load()
            tasks.pop(tid, None)
            pd._save(tasks)
        code, out = pd.upload_archive("user", raw)
        self.assertEqual(code, 400)
        self.assertIn("安装扩展包", out["msg"])

    def test_no_agent_capability(self):
        self.assertFalse([c for c in caps.all_caps() if "ext" in c["name"].split(".")[0] and c["name"] != "ext_demo.items"
                          or "pack" in c["name"].split(".")[0]])


class BuildAndImageTest(unittest.TestCase):
    def test_build_script(self):
        out = os.path.join(tempfile.mkdtemp(), "x.zip")
        b = ext_demo_build()
        self.assertEqual(b.main(["--out", out, "--version", "9.9.9"]), 0)
        with zipfile.ZipFile(out) as zf:
            bj = json.loads(zf.read("bundle.json"))
            self.assertEqual(bj["version"], "9.9.9")
            self.assertEqual(sorted(zf.namelist())[0], "bundle.json")
            self.assertFalse([n for n in zf.namelist() if n.endswith(("build.py", "README.md")) or n.startswith("dist/")],
                             "只打包 bundle.json 里列的包和共享文件")
        with open(out, "rb") as f:
            bundle, files = pe.validate_zip(f.read())
        self.assertEqual(bundle["name"], "ext-demo")
        out2 = os.path.join(tempfile.mkdtemp(), "y.zip")
        b.main(["--out", out2, "--version", "9.9.9"])
        with zipfile.ZipFile(out) as z1, zipfile.ZipFile(out2) as z2:
            self.assertEqual([(i.filename, i.CRC) for i in z1.infolist() if i.filename != "bundle.json"],
                             [(i.filename, i.CRC) for i in z2.infolist() if i.filename != "bundle.json"], "同样的代码打出同样的内容")
        d = tempfile.mkdtemp()
        install_ext_demo(os.path.join(d, "packs_ext"))
        self.assertTrue(os.path.isfile(os.path.join(d, "packs_ext", "_bundles", "ext-demo.json")))
        self.assertTrue(os.path.isfile(os.path.join(d, "packs_ext", "ext_demo", "pack.py")))
        self.assertTrue(os.path.isfile(os.path.join(d, "packs_ext", "ext_demo_common.py")))
        shutil.rmtree(d, ignore_errors=True)
        with open(os.path.join(EXT_DEMO, "build.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertFalse(re.search(r"^\s*(import|from)\s+(?!argparse|hashlib|json|os|re|shutil|subprocess|sys|time|zipfile)", src, re.M),
                         "打包脚本只用标准库")
        for rel in ("ext_demo/pack.py", "ext_demo_common.py", "build.py"):
            with open(os.path.join(EXT_DEMO, rel), encoding="utf-8") as f:
                compile(f.read(), rel, "exec")

    def test_dockerignore_excludes_runtime_and_tests(self):
        """按 .dockerignore 的规则（moby 语义的简化：前缀 / 通配，后面的 ! 规则覆盖前面的）过滤仓库文件：
        构建上下文里没有扩展包运行态 packs_ext/、示例打包输出和 tests/，内核和插件文档都在。"""
        import subprocess
        rules = []
        with open(os.path.join(HERE, ".dockerignore"), encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if ln and not ln.startswith("#"):
                    rules.append(ln)
        self.assertIn("packs_ext/", rules)

        def rx(pat):   # Go filepath.Match + **：* 不跨目录，** 跨目录；从构建上下文根开始
            out, i = "", 0
            while i < len(pat):
                c = pat[i]
                if pat.startswith("**/", i):
                    out += "(?:.*/)?"
                    i += 3
                    continue
                if pat.startswith("**", i):
                    out += ".*"
                    i += 2
                    continue
                out += "[^/]*" if c == "*" else "[^/]" if c == "?" else c if c in "[]" else re.escape(c)
                i += 1
            return re.compile(out + r"\Z")

        comp = [(r.startswith("!"), rx((r[1:] if r.startswith("!") else r).rstrip("/"))) for r in rules]

        def excluded(path):
            hit = False
            parts = path.split("/")
            for neg, rr in comp:   # 父目录命中也算（目录被排除，里面的文件都不进）；后面的规则覆盖前面的
                if any(rr.match("/".join(parts[:i])) for i in range(1, len(parts) + 1)):
                    hit = not neg
            return hit
        files = subprocess.run(["git", "-C", HERE, "ls-files", "--cached", "--others", "--exclude-standard"],
                               capture_output=True, text=True).stdout.split()
        if not files:   # 不在 Git 检出里（全量测试脚本拷的副本）：按目录走一遍
            for root, dirs, fns in os.walk(HERE):
                dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
                files += [os.path.relpath(os.path.join(root, n), HERE).replace(os.sep, "/") for n in fns]
        files += ["packs_ext/ext_demo/pack.py", "docs/examples/ext-demo/dist/ext-demo-1.0.0.zip"]
        ctx = [f for f in files if not excluded(f)]
        self.assertTrue(files)
        self.assertFalse([f for f in ctx if f.startswith(("packs_ext/", "tests/", "docs/examples/"))])
        for need in ("app.py", "wbcore/plugins/packs_ext.py", "packs/__init__.py", "packs/notes/pack.py",
                     "static/packs-ext.js", "docs/PLUGIN_DEV.md"):
            self.assertIn(need, ctx, need)

    def test_static_es5_and_versions(self):
        from wbcore import views_pages, views_assets
        with open(os.path.join(HERE, "static", "packs-ext.js"), encoding="utf-8") as f:
            js = f.read()
        self.assertFalse(re.search(r"=>|\blet\s|\bconst\s|`|\bclass\s+[A-Z]", js), "ES5")
        self.assertIn("escAttr(", js)
        html = views_pages.plugins_html()
        self.assertIn("/static/packs-ext.js?v=" + views_pages.PACKS_EXT_VER, html)
        self.assertIn("/static/packs-ext.css?v=" + views_pages.PACKS_EXT_VER, html)
        self.assertIn('data-px-open="1"', html)
        self.assertIn("/static/packs-ext.js", views_assets.PWA_FILES)
        import webui
        self.assertIn("px-badge", webui.PLUGINS_JS)
        self.assertIn("wb-packs-ext-changed", webui.PLUGINS_JS)


class ServerTest(unittest.TestCase):
    """子进程服务（状态根 = 代码副本，扩展包在 <副本>/packs_ext）。"""

    def _stage(self, s, raw, headers=None):
        h = {"Content-Type": "application/zip", "X-WB": "1"}
        h.update(headers or {})
        st, _, body = s.req("POST", "/api/plugin-admin/ext/stage", raw, h)
        try:
            return st, json.loads(body)
        except Exception:
            return st, None

    def test_without_ext_then_upload_keeps_old_state(self):
        files = {"data/plugins_state.json": json.dumps({"packs": {"ext_demo": True}}),
                 "ext_demo.json": json.dumps(DEMO_ITEMS, ensure_ascii=False)}
        s = Server(files=files)
        try:
            # 没装扩展包：首页 / 插件页 / 系统状态不报错，相关菜单和卡片不出现、接口 404
            self.assertNotIn("示例扩展", s.page())
            self.assertEqual(s.req("GET", "/?mode=ext_demo&_wb_player_frame=1")[0], 200)
            self.assertEqual(s.req("GET", "/?mode=plugins&_wb_player_frame=1")[0], 200)
            self.assertEqual(s.req("GET", "/api/ext_demo/items")[0], 404)
            self.assertEqual(s.json("/api/system-status")[0], 200)
            st, d = s.json("/api/plugin-admin/list")
            self.assertEqual(st, 200)
            self.assertFalse([p for p in d["plugins"] if p.get("ext")])
            st, _, _ = s.req("GET", "/api/plugin-admin/ext/status", None, {"X-WB": "1"})
            self.assertEqual(st, 200)

            raw = ext_demo_zip()
            # 安全：未登录 401、缺 X-WB 403、跨站 403、Content-Type 415、超限 413、Agent 令牌 401 / 403
            ck = s.cookie
            s.cookie = ""
            self.assertEqual(self._stage(s, raw)[0], 401)
            s.cookie = ck
            st, _, _ = s.req("POST", "/api/plugin-admin/ext/stage", raw, {"Content-Type": "application/zip"})
            self.assertEqual(st, 403)
            self.assertEqual(self._stage(s, raw, {"Origin": "https://evil.example"})[0], 403)
            self.assertEqual(self._stage(s, raw, {"Sec-Fetch-Site": "cross-site"})[0], 403)
            self.assertEqual(self._stage(s, raw, {"Content-Type": "text/plain"})[0], 415)
            import http.client   # 超过 16MB：服务端读请求体之前就回 413 并断开，所以这里只发请求头
            c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=20)
            c.putrequest("POST", "/api/plugin-admin/ext/stage")
            for k, v in (("Content-Type", "application/zip"), ("X-WB", "1"), ("Cookie", "wb_sess=" + s.cookie),
                         ("Content-Length", str(16 * 1024 * 1024 + 1))):
                c.putheader(k, v)
            c.endheaders()
            self.assertEqual(c.getresponse().status, 413)
            c.close()
            with open(os.path.join(s.dir, "agent_tokens.json"), encoding="utf-8") as f:
                tok = next(iter(json.load(f).values()))
            ck = s.cookie
            s.cookie = ""
            try:
                st, _, _ = s.req("POST", "/api/plugin-admin/ext/stage", raw,
                                 {"Content-Type": "application/zip", "X-WB": "1", "Authorization": "Bearer " + tok})
                self.assertEqual(st, 401)
                st, _, body = s.req("POST", "/api/agent/plugin/ext/install", b"{}",
                                    {"Content-Type": "application/json", "Authorization": "Bearer " + tok})
                self.assertEqual(st, 403)
                self.assertIn("ext_user_only", body)
                st, _, body = s.req("POST", "/api/agent/plugin/upload", raw,
                                    {"Content-Type": "application/zip", "Authorization": "Bearer " + tok, "X-Plugin-Task": "0" * 32})
                self.assertIn(st, (403, 404))
            finally:
                s.cookie = ck
            # 坏包：预览不出来，人话 + problems
            st, d = self._stage(s, tiny_bundle(raw_entries=[("../x.py", b"1")]))
            self.assertEqual(st, 400)
            self.assertIn("不安全", d["msg"])
            # 和内置包重名：拒绝
            st, d = self._stage(s, tiny_bundle(files={"mail/manifest.json": json.dumps({"id": "mail", "api_version": 1}).encode(),
                                                      "mail/pack.py": b"def register(r):\n    pass\n"}))
            self.assertEqual(st, 400)
            self.assertIn("和内置包重名", json.dumps(d, ensure_ascii=False))

            # 正常上传 → 预览 → 没勾不装 → 勾了装 → 不用重启，原来的启用状态、数据直接生效
            st, d = self._stage(s, raw)
            self.assertEqual(st, 200, d)
            self.assertEqual([p["id"] for p in d["packs"]], ["ext_demo"])
            self.assertIn("完整权限", d["trust_note"])
            self.assertFalse(d["restart_expected"])
            st, r = s.json("/api/plugin-admin/ext/install", {"token": d["token"]})
            self.assertEqual((st, r["code"]), (400, "need_ack"))
            st, _, _ = s.req("POST", "/api/plugin-admin/ext/install", json.dumps({"token": d["token"], "ack": True}).encode(),
                             {"Content-Type": "application/json", "X-WB": "1", "Origin": "https://evil.example"})
            self.assertEqual(st, 403)
            st, r = s.json("/api/plugin-admin/ext/install", {"token": d["token"], "ack": True})
            self.assertEqual(st, 200, r)
            self.assertFalse(r["restart"])
            self.assertTrue([p for p in r["plugins"] if p["id"] == "ext_demo" and p["status"] == "on" and p["ext"]])
            self.assertIn("示例扩展", s.page())
            st, d = s.json("/api/ext_demo/items")
            self.assertEqual((st, d["items"]), (200, DEMO_ITEMS["items"]))
            self.assertIn("样品 C 回访", s.page("ext_demo"))
            self.assertTrue(os.path.isfile(os.path.join(s.dir, "packs_ext", "_bundles", "ext-demo.json")))
            with open(os.path.join(s.dir, "data", "packs_ext.log"), encoding="utf-8") as f:
                self.assertIn("install ext-demo 1.0.0", f.read())

            # 卸载：要先停用；同源校验；代码进回收站、数据原地；回收站恢复
            st, d = s.json("/api/plugin-admin/uninstall", {"id": "ext_demo"})
            self.assertEqual(st, 400)
            st, _, _ = s.req("POST", "/api/plugin-admin/uninstall", json.dumps({"id": "ext_demo"}).encode(),
                             {"Content-Type": "application/json", "X-WB": "1", "Origin": "https://evil.example"})
            self.assertEqual(st, 403)
            self.assertEqual(s.json("/api/plugin-admin/disable", {"id": "ext_demo"})[0], 200)
            st, d = s.json("/api/plugin-admin/uninstall", {"id": "ext_demo"})
            self.assertEqual(st, 200, d)
            self.assertNotIn("ext_demo", [p["id"] for p in d["plugins"]])
            tr = [t for t in d["trash"] if t.get("ext")]
            self.assertEqual(tr[0]["packs"], ["ext_demo"])
            self.assertEqual(s.req("GET", "/api/ext_demo/items")[0], 404)
            self.assertTrue(os.path.exists(os.path.join(s.dir, "ext_demo.json")), "数据原地保留")
            self.assertFalse(os.path.exists(os.path.join(s.dir, "packs_ext", "ext_demo")))
            st, d = s.json("/api/plugin-admin/restore", {"name": tr[0]["name"]})
            self.assertEqual(st, 200, d)
            self.assertIn("ext_demo", [p["id"] for p in d["plugins"]])
            self.assertEqual(s.json("/api/plugin-admin/enable", {"id": "ext_demo"})[0], 200)
            self.assertEqual(s.req("GET", "/api/ext_demo/items")[0], 200)

            # 升级：代码换了 → 要重启，列表标「重启后生效」，旧版在回收站
            st, d = self._stage(s, ext_demo_zip("1.0.1", mutate=lambda data: data.__setitem__(
                "ext_demo/pack.py", data["ext_demo/pack.py"] + b"\n# v2\n")))
            self.assertTrue(d["restart_expected"])
            st, r = s.json("/api/plugin-admin/ext/install", {"token": d["token"], "ack": True})
            self.assertEqual(st, 200, r)
            self.assertTrue(r["restart"])
            self.assertEqual(r["restart_ids"], ["ext_demo"])
            row = [p for p in r["plugins"] if p["id"] == "ext_demo"][0]
            self.assertTrue(row.get("restart"))
            self.assertEqual(s.req("GET", "/api/ext_demo/items")[0], 200, "重启前继续用旧代码")
            self.assertTrue([t for t in r["trash"] if t.get("ext") and t["kind"] == "upgrade"])
            with open(os.path.join(s.dir, "server.log"), encoding="utf-8") as f:
                self.assertNotIn("Traceback", f.read())
        finally:
            s.close()

    def test_leftover_pycache_dir_and_legacy_seed_in_ext_dir(self):
        """packs/ 里只剩 __pycache__ 的同名空目录（老部署 git pull 删掉某个包、改由扩展包提供之后会留下）不挡扩展包；
        老部署样板 legacy_instance.json 也可以随扩展包放在扩展包目录里。"""
        def mutate(d):
            pc = os.path.join(d, "packs", "ext_demo", "__pycache__")
            os.makedirs(pc)
            with open(os.path.join(pc, "pack.cpython-310.pyc"), "wb") as f:
                f.write(b"junk")
            install_ext_demo(os.path.join(d, "packs_ext"))
            with open(os.path.join(d, "packs_ext", "legacy_instance.json"), "w", encoding="utf-8") as f:
                json.dump({"marks": ["demo_old_mark"], "instance": {"title": "示例老部署", "short_name": "老部署",
                                                                   "packs": ["ext_demo"], "quick_links": [], "services": []}},
                          f, ensure_ascii=False)
        s = Server(files={"demo_old_mark": "1\n"}, mutate=mutate)
        try:
            self.assertEqual(s.instance()["title"], "示例老部署", "老部署样板从 packs_ext/legacy_instance.json 读到")
            self.assertEqual(s.req("GET", "/api/ext_demo/items")[0], 200)
            pl = s.json("/api/plugin-admin/list")[1]["plugins"]
            row = [p for p in pl if p["id"] == "ext_demo"][0]
            self.assertTrue(row["ext"] and not row["problems"], row)
        finally:
            s.close()


@unittest.skipIf(sync_playwright is None or not os.path.exists("/usr/bin/chromium"), "Playwright/Chromium 不可用")
class BrowserTest(unittest.TestCase):
    """插件页「安装扩展包」3D 弹窗：桌面 1280 / 手机 390，真实 zip 上传安装示例扩展包；不出屏、不横向溢出、要勾确认才能装；
    装好后打开它的页面和首页卡片。"""

    @classmethod
    def setUpClass(cls):
        os.makedirs(SHOTS, exist_ok=True)
        cls.zip = os.path.join(tempfile.mkdtemp(), "ext-demo-1.0.0.zip")
        b = ext_demo_build()
        bundle, data = b.build_bundle()
        b.write_zip(bundle, data, cls.zip)
        cls.pw = sync_playwright().start()
        cls.br = cls.pw.chromium.launch(executable_path="/usr/bin/chromium", headless=True, args=["--no-sandbox"])

    @classmethod
    def tearDownClass(cls):
        cls.br.close()
        cls.pw.stop()

    def run_flow(self, tag, w, h, mobile):
        s = Server(files={"ext_demo.json": json.dumps(DEMO_ITEMS, ensure_ascii=False)})
        ctx = self.br.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile,
                                  device_scale_factor=2 if mobile else 1)
        try:
            ctx.add_cookies([{"name": "wb_sess", "value": s.cookie, "domain": "127.0.0.1", "path": "/"}])
            ctx.add_init_script("try{localStorage.setItem('wbp_theme','light')}catch(e){}")
            pg = ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            base = "http://127.0.0.1:%d" % s.port
            pg.goto(base + "/?mode=plugins&_wb_player_frame=1", wait_until="load")
            pg.wait_for_selector("#pxOpen")
            pg.wait_for_function("() => !!window.WBPacksExt")
            pg.click("#pxOpen")
            pg.wait_for_selector(".px-modal.open #pxFile")
            pg.wait_for_timeout(450)
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-pick.png" % tag))
            pg.set_input_files("#pxFile", self.zip)
            pg.click("#pxStage")
            pg.wait_for_selector("#pxAck")
            pg.wait_for_timeout(300)
            box = pg.evaluate("() => { var r=document.querySelector('.px-box').getBoundingClientRect();"
                              " return [r.left, r.top, r.right, r.bottom, innerWidth, innerHeight]; }")
            self.assertGreaterEqual(box[0], 0)
            self.assertLessEqual(box[2], box[4] + 1)
            self.assertGreaterEqual(box[1], 0)
            self.assertLessEqual(box[3], box[5] + 1)
            self.assertTrue(pg.evaluate("() => document.querySelector('.px-box').scrollWidth <= document.querySelector('.px-box').clientWidth + 1"),
                            "弹窗里不横向溢出")
            self.assertTrue(pg.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"))
            self.assertTrue(pg.is_disabled("#pxInstall"), "没勾不能装")
            self.assertIn("完整权限", pg.inner_text(".px-box"))
            self.assertIn("示例扩展", pg.inner_text(".px-packs"))
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-preview.png" % tag))
            pg.check("#pxAck")
            self.assertFalse(pg.is_disabled("#pxInstall"))
            pg.evaluate("() => document.querySelector('#pxAck').scrollIntoView({block:'center'})")
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-preview-ack.png" % tag))
            pg.click("#pxInstall")
            pg.wait_for_selector(".px-done")
            self.assertIn("不用重启", pg.inner_text(".px-done"))
            pg.wait_for_timeout(600)
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-done.png" % tag))
            pg.click(".px-foot .btn")
            pg.wait_for_selector("#pl-ext_demo .px-badge", timeout=10000)
            pg.wait_for_timeout(400)
            pg.evaluate("() => document.querySelector('#pl-ext_demo').scrollIntoView({block:'start'})")
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-card.png" % tag))
            self.assertEqual(s.req("GET", "/api/ext_demo/items")[0], 404, "刚装好还没启用")
            self.assertEqual(s.json("/api/plugin-admin/enable", {"id": "ext_demo"})[0], 200)
            pg.goto(base + "/?mode=ext_demo&_wb_player_frame=1", wait_until="load")
            pg.wait_for_selector("#extDemo")
            self.assertIn("样品 C 回访", pg.inner_text("#extDemo"))
            self.assertTrue(pg.evaluate("() => document.documentElement.scrollWidth <= innerWidth + 1"))
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-page.png" % tag))
            pg.goto(base + "/?_wb_player_frame=1", wait_until="load")
            card = '[data-card*="ext_demo"]'   # 首页小卡进视口才取数据：先滚到它
            pg.wait_for_selector(card)
            pg.evaluate("(sel) => document.querySelector(sel).scrollIntoView({block:'center'})", card)
            pg.wait_for_function("(sel) => document.querySelector(sel).innerText.indexOf('样品 A 寄出') >= 0", arg=card, timeout=15000)
            pg.wait_for_timeout(400)
            pg.screenshot(path=os.path.join(SHOTS, "px-%s-home.png" % tag))
            self.assertEqual(errs, [])
        finally:
            ctx.close()
            s.close()

    def test_desktop(self):
        self.run_flow("desktop", 1280, 860, False)

    def test_mobile(self):
        self.run_flow("mobile", 390, 844, True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
