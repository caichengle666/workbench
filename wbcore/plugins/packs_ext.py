"""扩展包（2026-12-04）：可信第一方代码，用户在插件页「安装扩展包」上传 zip 装到状态目录 packs_ext/。

为什么有它：只适合某个部署自己的整包功能（行业专用页面、对接内部系统等）不必进公开仓库和镜像；公开版镜像 + 装上扩展包 + 备份恢复 = 部署方自己的完整版。
扩展包和 packs/ 里的内置包是同一套 register(r) 接口、同一个进程运行，功能完全一样——所以它是「完整权限的代码」，
只有登录用户在页面上（X-WB + 同源）勾了「我知道这是完整权限的代码」才装，Agent 一律不能装。

目录（状态根下，容器里是 /data）：
  packs_ext/<包 id>/…             扩展包代码（加载见 wbcore/plugins/packs.py：追加到 `packs` 包的 __path__，内置优先）
  packs_ext/<名>.py | <名>.json    共享模块 / 文件（比如 common.py → `from packs.common import …`；legacy_instance.json）
  packs_ext/_bundles/<扩展包名>.json  装了哪个扩展包、版本、包含哪些包和共享文件（带 sha256）；没有它也照样加载（手动解压的）
  data/packs_ext_tmp/<令牌>/       上传后、确认前的暂存（30 分钟过期，不进备份）
  data/packs_ext_trash/<时间>-<名>-<uninstall|upgrade|replaced>/  升级前的旧版 / 卸载的代码（回收站，可回退，最多 20 份，不进备份）
  data/packs_ext.log               安装 / 升级 / 卸载 / 回退 / 彻底删除的审计（.log 不进备份）

zip 格式（docs/PLUGIN_DEV.md §21）：根目录一个 bundle.json，其余文件就是 packs_ext/ 里的样子（<包 id>/…、共享文件），
bundle.json 列出包、共享文件、每个文件的大小和 sha256。

热加载还是重启：这个进程里从没导入过的包（第一次装、或卸载后装回同一版）当场加载，不用重启；
已经导入过、代码变了的（升级、回退）或者共享模块变了的，新代码要重启服务后生效——旧代码继续跑到重启，页面上标「重启后生效」。
Python 里把已导入的模块换掉没法做到干净（别的模块还拿着旧函数），所以不做半吊子的热替换。
"""
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import zipfile
import zlib

from wbcore import util as _util
from wbcore.plugins import packs as _ext

FORMAT = "wb-ext-bundle"
FORMAT_VERSION = 1
ARCHIVE_MAX = 16 * 1024 * 1024        # 上传的 zip 本身
UNPACKED_MAX = 32 * 1024 * 1024       # 解压后合计
FILE_MAX = 4 * 1024 * 1024            # 单个文件
FILES_MAX = 500
DEPTH_MAX = 6
BOMB_RATIO = 100                      # 单个条目压缩比超过它（且解压后 > 1MB）当解压炸弹
BUNDLE_JSON_MAX = 512 * 1024
STAGE_TTL = 30 * 60
TRASH_KEEP = 20
ALLOWED_EXT = (".py", ".json", ".js", ".css", ".html", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
               ".txt", ".md")
SEG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
SHARED_RE = re.compile(r"[a-z][a-z0-9_]{0,31}\.(py|json)")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9_\-]{1,47}")
VER_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_\-]{0,39}")
TOKEN_RE = re.compile(r"[0-9a-f]{32}")
TRASH_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-z0-9_\-]{1,48}-(uninstall|upgrade|replaced)(-[0-9]{1,3})?")
META_DIR = "_bundles"
TRUST_NOTE = ("扩展包是完整权限的代码：和工作台在同一个进程里运行，能读写工作台的全部数据和密钥、能联网、能执行任何操作。"
              "只装你自己或你信任的人打包的扩展包。")

_lock = threading.RLock()
PENDING = {}   # 扩展包 id -> 说明：新代码已经放好，要重启服务才生效


class ExtError(ValueError):
    def __init__(self, msg, problems=None, status=400, code=""):
        ValueError.__init__(self, msg)
        self.problems = list(problems or [])
        self.status = status
        self.code = code


# ---------------------------------------------------------------- 路径
def ext_dir():
    return _ext.ext_dir()


def _data_root():
    return os.path.join(_ext.STATE_DIR, "data")


def tmp_root():
    return os.path.join(_data_root(), "packs_ext_tmp")


def trash_root():
    return os.path.join(_data_root(), "packs_ext_trash")


def _meta_path(name):
    return os.path.join(ext_dir(), META_DIR, name + ".json")


def _audit(what):
    try:
        _util.append_log(os.path.join(_data_root(), "packs_ext.log"),
                         "%s user %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(what)[:500].replace("\n", " ")))
    except Exception as e:
        print("[packs-ext] 审计日志写不了：%r" % (e,), flush=True)


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj, mode=0o600):
    _util.atomic_write_json(path, obj, mode=mode, indent=1, fsync=True, makedirs=True)


def installed_bundles():
    """{扩展包名: bundle 元数据}（_bundles/ 下的；手动解压的扩展包没有）。"""
    out = {}
    d = os.path.join(ext_dir(), META_DIR)
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json") or not NAME_RE.fullmatch(n[:-5]):
            continue
        m = _read_json(os.path.join(d, n))
        if isinstance(m, dict) and isinstance(m.get("packs"), list):
            out[n[:-5]] = m
    return out


def ext_pack_ids():
    """扩展包目录里现在有的包 id（磁盘上，不管加没加载）。"""
    base = ext_dir()
    try:
        return sorted(d for d in os.listdir(base) if _ext._is_pack_dir(base, d))
    except OSError:
        return []


def _owner(pid, bundles=None):
    for name, m in (bundles if bundles is not None else installed_bundles()).items():
        if pid in (m.get("packs") or []):
            return name, m
    return "", None


def _builtin_ids():
    base = _ext.packs_dir()
    try:
        return set(d for d in os.listdir(base) if _ext._is_pack_dir(base, d))
    except OSError:
        return set()


def _builtin_names():
    """packs/ 下已经有的名字（目录和 .py）：共享模块不能和它们重名。"""
    try:
        return set(os.listdir(_ext.packs_dir()))
    except OSError:
        return set()


# ---------------------------------------------------------------- 校验
def _safe_name(info):
    name = info.filename
    if not isinstance(name, str) or not name or "\x00" in name or "\\" in name or name.startswith("/") \
            or re.match(r"[A-Za-z]:", name):
        raise ExtError("压缩包里有不安全的路径：%s" % str(name)[:100])
    if any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise ExtError("压缩包里有不安全的路径（控制字符）")
    is_dir = name.endswith("/")
    parts = name.rstrip("/").split("/")
    if not parts or any(not p or p in (".", "..") or not SEG_RE.fullmatch(p) for p in parts):
        raise ExtError("压缩包里有不安全的路径：%s" % name[:100])
    if len(parts) > DEPTH_MAX:
        raise ExtError("层级太深（最多 %d 层）：%s" % (DEPTH_MAX, name[:100]))
    if "__pycache__" in parts:
        raise ExtError("不要打包 __pycache__：%s" % name[:100])
    mode = (info.external_attr >> 16) & 0xFFFF
    kind = stat.S_IFMT(mode)
    if kind == stat.S_IFLNK:
        raise ExtError("扩展包不能包含符号链接：%s" % name[:100])
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise ExtError("扩展包不能包含特殊文件：%s" % name[:100])
    if info.flag_bits & 0x1:
        raise ExtError("不接受加密的 zip")
    if is_dir and kind not in (0, stat.S_IFDIR):
        raise ExtError("压缩包目录项不对：%s" % name[:100])
    return "/".join(parts), is_dir


def _ext_ok(path):
    leaf = path.rsplit("/", 1)[-1].lower()
    return "." in leaf and ("." + leaf.rsplit(".", 1)[-1]) in ALLOWED_EXT


def _check_bundle(b):
    """bundle.json 的形状。返回规范化后的 dict。"""
    if not isinstance(b, dict):
        raise ExtError("bundle.json 要是 JSON 对象")
    if b.get("format") != FORMAT:
        raise ExtError("这不是扩展包（bundle.json 的 format 应为 %s）" % FORMAT)
    if b.get("format_version") != FORMAT_VERSION:
        if isinstance(b.get("format_version"), int) and b["format_version"] > FORMAT_VERSION:
            raise ExtError("这个扩展包来自更新的工作台版本，请先升级工作台")
        raise ExtError("bundle.json 的 format_version 应为 %d" % FORMAT_VERSION)
    if b.get("api_version", _ext.PACK_API_VERSION) != _ext.PACK_API_VERSION:
        raise ExtError("扩展包的 api_version 和这个工作台不一致（应为 %d）" % _ext.PACK_API_VERSION)
    name, ver = b.get("name"), b.get("version")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ExtError("bundle.json 的 name 不合法（2–48 位小写字母、数字、- 和 _）")
    if not isinstance(ver, str) or not VER_RE.fullmatch(ver):
        raise ExtError("bundle.json 的 version 不合法")
    packs = b.get("packs")
    if not isinstance(packs, list) or not 1 <= len(packs) <= 32 or len(set(packs)) != len(packs) \
            or not all(isinstance(p, str) and _ext.ID_RE.fullmatch(p) for p in packs):
        raise ExtError("bundle.json 的 packs 要是 1–32 个不重复的包 id（[a-z][a-z0-9_]{1,31}）")
    shared = b.get("shared", [])
    if not isinstance(shared, list) or len(shared) > 32 or len(set(shared)) != len(shared) \
            or not all(isinstance(x, str) and SHARED_RE.fullmatch(x) for x in shared):
        raise ExtError("bundle.json 的 shared 要是共享文件名列表（如 common.py、xxx.json）")
    for x in shared:
        stem = x.rsplit(".", 1)[0]
        if stem in packs:
            raise ExtError("共享文件 %s 和包 %s 重名" % (x, stem))
    files = b.get("files")
    if not isinstance(files, list) or not files or len(files) > FILES_MAX:
        raise ExtError("bundle.json 的 files 要列出全部文件（最多 %d 个）" % FILES_MAX)
    fl = {}
    for f in files:
        if not isinstance(f, dict) or not isinstance(f.get("path"), str) or isinstance(f.get("size"), bool) \
                or not isinstance(f.get("size"), int) or f["size"] < 0 \
                or not (isinstance(f.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])):
            raise ExtError("bundle.json 的 files 每项要有 path、size、sha256")
        if f["path"] in fl:
            raise ExtError("bundle.json 里文件重复：%s" % f["path"][:100])
        fl[f["path"]] = f
    out = {"format": FORMAT, "format_version": FORMAT_VERSION, "api_version": _ext.PACK_API_VERSION,
           "name": name, "version": ver, "title": str(b.get("title") or name)[:40], "desc": str(b.get("desc") or "")[:300],
           "packs": list(packs), "shared": list(shared), "built_at": str(b.get("built_at") or "")[:40],
           "source": str(b.get("source") or "")[:80],
           "files": [{"path": f["path"], "size": f["size"], "sha256": f["sha256"]} for f in files]}
    return out, fl


def _compile_check(path, data):
    try:
        src = data.decode("utf-8")
    except UnicodeDecodeError:
        return "%s 不是 UTF-8 文本" % path
    try:
        compile(src, "packs_ext/" + path, "exec", dont_inherit=True)
    except SyntaxError as e:
        return "%s 第 %s 行语法错误：%s" % (path, e.lineno, (e.msg or "")[:80])
    except (ValueError, TypeError) as e:
        return "%s 编译不过：%s" % (path, str(e)[:80])
    return ""


def validate_zip(raw):
    """校验上传的扩展包 zip，返回 (bundle, {路径: 字节})。任何一项不过 raise ExtError（人话 + problems）。"""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ExtError("请选择一个扩展包 zip")
    if len(raw) > ARCHIVE_MAX:
        raise ExtError("扩展包 zip 最大 %s" % _util.human_size(ARCHIVE_MAX), status=413)
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw), "r")
    except (zipfile.BadZipFile, OSError, ValueError):
        raise ExtError("文件不是有效的 zip")
    with zf:
        infos = zf.infolist()
        if len(infos) > FILES_MAX + 100:
            raise ExtError("zip 里条目太多（最多 %d 个文件）" % FILES_MAX)
        entries, seen, dirs, total = {}, set(), [], 0
        for info in infos:
            path, is_dir = _safe_name(info)
            if is_dir:
                dirs.append(path)
                continue
            key = path.casefold()
            if key in seen:
                raise ExtError("zip 里有重名文件：%s" % path[:100])
            seen.add(key)
            limit = BUNDLE_JSON_MAX if path == "bundle.json" else FILE_MAX
            if info.file_size > limit:
                raise ExtError("文件 %s 太大（单个最多 %s）" % (path[:100], _util.human_size(limit)), status=413)
            if info.file_size > 1024 * 1024 and info.file_size > BOMB_RATIO * max(1, info.compress_size):
                raise ExtError("%s 的压缩比异常（疑似解压炸弹）" % path[:100], status=413)
            total += info.file_size
            if total > UNPACKED_MAX:
                raise ExtError("解压后合计超过 %s" % _util.human_size(UNPACKED_MAX), status=413)
            entries[path] = info
        if "bundle.json" not in entries:
            if "manifest.json" in entries:
                raise ExtError("这是一个用户插件包（根目录是 manifest.json），请用上面的「上传 ZIP 并校验」")
            raise ExtError("zip 根目录要有 bundle.json（不要再套一层文件夹）")
        try:
            with zf.open(entries["bundle.json"]) as f:
                bj = f.read(BUNDLE_JSON_MAX + 1)
            bundle, declared = _check_bundle(json.loads(bj.decode("utf-8")))
        except ExtError:
            raise
        except Exception:
            raise ExtError("bundle.json 不是有效的 UTF-8 JSON")
        packs, shared = set(bundle["packs"]), set(bundle["shared"])
        for d in dirs:
            if d.split("/")[0] not in packs:
                raise ExtError("zip 里有不属于任何包的目录：%s" % d[:100])
        problems = []
        files = {}
        for path, info in entries.items():
            if path == "bundle.json":
                continue
            parts = path.split("/")
            if len(parts) == 1:
                if path not in shared:
                    raise ExtError("根目录的 %s 不在 bundle.json 的 shared 里" % path[:100])
            elif parts[0] not in packs:
                raise ExtError("%s 不属于 bundle.json 里列的任何包" % path[:100])
            if not _ext_ok(path):
                raise ExtError("不收这种文件：%s（只收 %s）" % (path[:100], " ".join(ALLOWED_EXT)))
            d = declared.get(path)
            if not d:
                raise ExtError("%s 不在 bundle.json 的 files 清单里" % path[:100])
            try:
                with zf.open(info) as f:
                    data = f.read(FILE_MAX + 1)
            except (OSError, RuntimeError, zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error):
                raise ExtError("读取 %s 失败" % path[:100])
            if len(data) != info.file_size or len(data) != d["size"]:
                raise ExtError("%s 的大小和清单不一致" % path[:100])
            if hashlib.sha256(data).hexdigest() != d["sha256"]:
                raise ExtError("%s 的 sha256 和清单不一致（文件被改过或损坏）" % path[:100])
            files[path] = data
        missing = [p for p in declared if p not in files]
        if missing:
            raise ExtError("清单里的 %s 在 zip 里找不到" % missing[0][:100])
        for x in shared:
            if x not in files:
                raise ExtError("共享文件 %s 在 zip 里找不到" % x)
        for pid in bundle["packs"]:
            mp = files.get(pid + "/manifest.json")
            if mp is None:
                problems.append("包 %s 缺 manifest.json" % pid)
            else:
                try:
                    m = json.loads(mp.decode("utf-8"))
                    if not isinstance(m, dict):
                        raise ValueError
                    if m.get("id") != pid:
                        problems.append("%s/manifest.json 的 id 和目录名不一致" % pid)
                    if m.get("api_version") != _ext.PACK_API_VERSION:
                        problems.append("%s/manifest.json 的 api_version 应为 %d" % (pid, _ext.PACK_API_VERSION))
                except Exception:
                    problems.append("%s/manifest.json 不是有效的 JSON 对象" % pid)
            if (pid + "/pack.py") not in files:
                problems.append("包 %s 缺 pack.py（里面要有 register(r)）" % pid)
        for path, data in sorted(files.items()):
            if path.endswith(".py"):
                err = _compile_check(path, data)
                if err:
                    problems.append(err)
            elif path.endswith(".json"):
                try:
                    json.loads(data.decode("utf-8"))
                except Exception:
                    problems.append("%s 不是有效的 JSON" % path)
        if problems:
            raise ExtError("扩展包检查没通过", problems=problems)
    _check_conflicts(bundle)
    return bundle, files


def _check_conflicts(bundle):
    """和内置包、用户插件、内置模块冲突的一律拒绝（内置优先）。"""
    builtin = _builtin_ids()
    names = _builtin_names()
    problems = []
    for pid in bundle["packs"]:
        if pid in builtin or (pid in _ext.PACKS and not _ext.is_ext(pid)):
            problems.append("包 id「%s」和内置包重名，不能装（内置优先）" % pid)
        try:
            from wbcore.plugins import host as _ph
            if os.path.isdir(os.path.join(_ph._plugins_dir(), pid)):
                problems.append("包 id「%s」和你已装的用户插件重名，先删掉那个插件再装" % pid)
        except Exception:
            pass
    for x in bundle["shared"]:
        stem = x.rsplit(".", 1)[0]
        if x in names or stem in names or stem in builtin or x == "__init__.py":
            problems.append("共享文件「%s」和内置的 packs/%s 重名，不能装" % (x, stem))
        if stem in ext_pack_ids():
            problems.append("共享文件「%s」和已装的扩展包「%s」重名" % (x, stem))
    if problems:
        raise ExtError("和现有的东西重名", problems=problems, code="conflict")


# ---------------------------------------------------------------- 暂存 + 预览
def _clean_tmp():
    root = tmp_root()
    try:
        names = os.listdir(root)
    except OSError:
        return
    now = time.time()
    for n in names:
        p = os.path.join(root, n)
        try:
            if now - os.stat(p).st_mtime > STAGE_TTL:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


def _write_tree(root, files):
    for path, data in files.items():
        dst = os.path.join(root, *path.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data)
        os.chmod(dst, 0o644)


def stage(raw):
    """上传 -> 校验 -> 放进 data/packs_ext_tmp/<令牌>/ -> 预览。不装、不执行任何上传的代码。"""
    bundle, files = validate_zip(raw)
    _clean_tmp()
    token = secrets.token_hex(16)
    root = os.path.join(tmp_root(), token)
    os.makedirs(os.path.join(root, "code"), mode=0o700)
    try:
        os.chmod(tmp_root(), 0o700)
    except OSError:
        pass
    try:
        _write_tree(os.path.join(root, "code"), files)
        _write_json(os.path.join(root, "bundle.json"), bundle)
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    _audit("stage %s %s（%d 个文件）" % (bundle["name"], bundle["version"], len(files)))
    return preview(token, bundle)


def _staged(token):
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise ExtError("令牌不对", status=400)
    root = os.path.join(tmp_root(), token)
    b = _read_json(os.path.join(root, "bundle.json"))
    if not isinstance(b, dict) or not os.path.isdir(os.path.join(root, "code")):
        raise ExtError("这次上传已经过期或用掉了，请重新上传", status=404, code="gone")
    if time.time() - os.stat(root).st_mtime > STAGE_TTL:
        shutil.rmtree(root, ignore_errors=True)
        raise ExtError("这次上传已经过期（30 分钟），请重新上传", status=404, code="gone")
    return root, b


def _pack_manifest(base, pid):
    m = _read_json(os.path.join(base, pid, "manifest.json"), {})
    return m if isinstance(m, dict) else {}


def preview(token, bundle=None):
    root, b = _staged(token) if bundle is None else (os.path.join(tmp_root(), token), bundle)
    code = os.path.join(root, "code")
    bundles = installed_bundles()
    on_disk = set(ext_pack_ids())
    packs = []
    for pid in b["packs"]:
        m = _pack_manifest(code, pid)
        cur = _pack_manifest(ext_dir(), pid) if pid in on_disk else {}
        own, _ = _owner(pid, bundles)
        fl = [f for f in b["files"] if f["path"].startswith(pid + "/")]
        packs.append({"id": pid, "name": str(m.get("name") or pid)[:40], "version": str(m.get("version") or "")[:40],
                      "desc": str(m.get("desc") or "")[:300], "provides": [str(x)[:60] for x in (m.get("provides") or [])][:12],
                      "action": "upgrade" if pid in on_disk else "install",
                      "current_version": str(cur.get("version") or "")[:40], "current_bundle": own,
                      "files": len(fl), "bytes": sum(f["size"] for f in fl)})
    shared = []
    for x in b["shared"]:
        cur = os.path.join(ext_dir(), x)
        new_sha = next((f["sha256"] for f in b["files"] if f["path"] == x), "")
        act = "new" if not os.path.isfile(cur) else ("same" if _ext.file_sha(cur) == new_sha else "replace")
        shared.append({"name": x, "action": act, "size": next((f["size"] for f in b["files"] if f["path"] == x), 0)})
    restart = bool(_restart_reasons(b, code))
    warnings = []
    for p in packs:
        if p["current_bundle"] and p["current_bundle"] != b["name"]:
            warnings.append("「%s」现在来自扩展包 %s，会换成这个扩展包里的版本" % (p["name"], p["current_bundle"]))
    return {"ok": True, "token": token, "ttl": STAGE_TTL,
            "bundle": {k: b.get(k) for k in ("name", "version", "title", "desc", "built_at", "source")},
            "installed_version": str((bundles.get(b["name"]) or {}).get("version") or ""),
            "packs": packs, "shared": shared,
            "files": [{"path": f["path"], "size": f["size"]} for f in b["files"]],
            "file_count": len(b["files"]), "total_bytes": sum(f["size"] for f in b["files"]),
            "restart_expected": restart, "warnings": warnings, "trust_note": TRUST_NOTE}


def cancel(token):
    root, b = _staged(token)
    shutil.rmtree(root, ignore_errors=True)
    _audit("cancel %s %s" % (b.get("name"), b.get("version")))
    return {"ok": True, "msg": "已取消"}


# ---------------------------------------------------------------- 要不要重启
def _mod_loaded(pid):
    pre = "packs.%s" % pid
    return any(k == pre or k.startswith(pre + ".") for k in list(sys.modules))


def _restart_reasons(bundle, code_root):
    """新代码放进去以后，哪些包得重启才生效：{包 id: 原因}；共享模块变了算所有包。"""
    out = {}
    shared_changed = []
    for x in bundle.get("shared") or []:
        if not x.endswith(".py"):
            continue
        mod = "packs." + x[:-3]
        if mod in sys.modules:
            new = _ext.file_sha(os.path.join(code_root, x))
            old = _ext.LOADED_SHARED.get(x) or _ext.file_sha(getattr(sys.modules[mod], "__file__", "") or "")
            if new != old:
                shared_changed.append(x)
    for pid in bundle.get("packs") or []:
        if shared_changed:
            out[pid] = "共享模块 %s 换了" % "、".join(shared_changed)
        elif _mod_loaded(pid):
            if _ext.tree_sig(os.path.join(code_root, pid)) != _ext.LOADED_SIG.get(pid):
                out[pid] = "代码换了"
    return out


# ---------------------------------------------------------------- 放进去（安装 / 升级 / 回退共用）
def _new_trash(name, kind):
    t = time.strftime("%Y%m%d-%H%M%S")
    base = "%s-%s-%s" % (t, name, kind)
    dst = os.path.join(trash_root(), base)
    n = 1
    while os.path.exists(dst):
        n += 1
        dst = os.path.join(trash_root(), "%s-%d" % (base, n))
    return dst


def _move(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError:
        shutil.move(src, dst)


def _prune_trash():
    root = trash_root()
    try:
        names = sorted(n for n in os.listdir(root) if TRASH_RE.fullmatch(n))
    except OSError:
        return
    for n in names[:max(0, len(names) - TRASH_KEEP)]:
        shutil.rmtree(os.path.join(root, n), ignore_errors=True)


def _uninstalled_mark(pids, on):
    """plugins_state.json 的 packs_ext_uninstalled：卸载了的扩展包 id（预检据此不把它当成「缺包」）。"""
    with _ext._lock:
        s = _ext._read_state()
        d = s.get("packs_ext_uninstalled") if isinstance(s.get("packs_ext_uninstalled"), dict) else {}
        ch = False
        for pid in pids:
            if on and pid not in d:
                d[pid] = int(time.time())
                ch = True
            elif not on and pid in d:
                d.pop(pid)
                ch = True
        if ch:
            if d:
                s["packs_ext_uninstalled"] = d
            else:
                s.pop("packs_ext_uninstalled", None)
            _ext._write_state(s)


def _apply(code_root, bundle, kind, trash_kind):
    """把 code_root 下的包和共享文件放进 packs_ext/；被替换的旧文件进回收站一份（trash_kind）。
    任一步失败按日志倒序撤销。返回 {trash, replaced_packs, replaced_shared}。调用方持 _lock。"""
    base = ext_dir()
    os.makedirs(base, exist_ok=True)
    bundles = installed_bundles()
    journal = []
    trash = ""
    replaced_p, replaced_s = [], []
    old_meta = {}
    try:
        for pid in bundle["packs"]:
            if os.path.lexists(os.path.join(base, pid)):
                replaced_p.append(pid)
                own, m = _owner(pid, bundles)
                if own and own not in old_meta:
                    old_meta[own] = m
        for x in bundle["shared"]:
            if os.path.lexists(os.path.join(base, x)):
                replaced_s.append(x)
        if replaced_p or replaced_s:
            trash = _new_trash(bundle["name"], trash_kind)
            os.makedirs(os.path.join(trash, "code"))
            for pid in replaced_p:
                dst = os.path.join(trash, "code", pid)
                _move(os.path.join(base, pid), dst)
                journal.append((dst, os.path.join(base, pid)))
            for x in replaced_s:
                dst = os.path.join(trash, "code", x)
                _move(os.path.join(base, x), dst)
                journal.append((dst, os.path.join(base, x)))
            vers = sorted(set(str(m.get("version") or "") for m in old_meta.values()))
            _write_json(os.path.join(trash, "meta.json"), {
                "kind": trash_kind, "bundle": bundle["name"], "at": int(time.time()),
                "version": "、".join(v for v in vers if v) or "", "packs": replaced_p, "shared": replaced_s,
                "replaced_by": bundle["version"], "bundles": old_meta})
        for pid in bundle["packs"]:
            dst = os.path.join(base, pid)
            _move(os.path.join(code_root, pid), dst)
            journal.append((dst, None))
        for x in bundle["shared"]:
            dst = os.path.join(base, x)
            _move(os.path.join(code_root, x), dst)
            journal.append((dst, None))
    except BaseException:
        for a, b in reversed(journal):
            try:
                if b is None:
                    shutil.rmtree(a, ignore_errors=True) if os.path.isdir(a) else os.unlink(a)
                else:
                    _move(a, b)
            except OSError as ex:
                print("[packs-ext] 撤销 %s 失败：%r" % (a, ex), flush=True)
        if trash:
            shutil.rmtree(trash, ignore_errors=True)
        raise
    # 元数据：新扩展包记一份；被它拿走了包的旧扩展包，把这些包从旧记录里去掉
    meta = dict(bundle, installed_at=int(time.time()), how=kind)
    _write_json(_meta_path(bundle["name"]), meta, mode=0o644)
    for name, m in bundles.items():
        if name == bundle["name"]:
            continue
        left = [p for p in (m.get("packs") or []) if p not in bundle["packs"]]
        if left != (m.get("packs") or []):
            if left:
                _write_json(_meta_path(name), dict(m, packs=left), mode=0o644)
            else:
                try:
                    os.unlink(_meta_path(name))
                except OSError:
                    pass
    _prune_trash()
    return {"trash": os.path.basename(trash) if trash else "", "replaced_packs": replaced_p, "replaced_shared": replaced_s}


def _activate(bundle, reasons):
    """放好之后：能热加载的当场加载，不能的记进 PENDING。返回 (loaded, errors, restart_ids)。"""
    _ext._ensure_ext_path()
    later = [p for p in bundle["packs"] if p in reasons]
    for p in later:
        PENDING[p] = reasons[p]
    now = [p for p in bundle["packs"] if p not in reasons]
    for p in now:
        PENDING.pop(p, None)
    res = _ext.load_ext([p for p in now if p not in _ext.PACKS or not _ext.is_ext(p)]) if now else {}
    errors = {k: v for k, v in res.items() if v}
    loaded = [p for p in now if not errors.get(p)]
    return loaded, errors, later


def _result(bundle, done, loaded, errors, later, verb):
    if later:
        msg = "已%s「%s」%s；%s要重启服务后生效（重启前继续用旧代码）。" % (
            verb, bundle.get("title") or bundle["name"], bundle["version"], "、".join(later))
    else:
        msg = "已%s「%s」%s，不用重启。" % (verb, bundle.get("title") or bundle["name"], bundle["version"])
    if errors:
        msg += " 有包没加载成功：" + "；".join("%s：%s" % (k, v) for k, v in errors.items())
    if done.get("trash"):
        msg += " 旧版在回收站里，可以回退。"
    return {"ok": True, "msg": msg, "loaded": loaded, "errors": errors, "restart": bool(later),
            "restart_ids": later, "trash": done.get("trash") or ""}


def install(token, ack):
    """用户勾了「我知道这是完整权限的代码」之后安装 / 升级。"""
    if ack is not True:
        raise ExtError("要先勾选「我知道这是完整权限的代码」", code="need_ack")
    with _lock:
        root, b = _staged(token)
        code = os.path.join(root, "code")
        bundle, declared = _check_bundle(b)
        for path, f in declared.items():   # 暂存目录里的文件再核一遍（防止上传后被动过）
            fp = os.path.join(code, *path.split("/"))
            if not os.path.isfile(fp) or os.path.islink(fp) or _ext.file_sha(fp) != f["sha256"]:
                raise ExtError("暂存的文件对不上了，请重新上传", status=409)
        _check_conflicts(bundle)
        reasons = _restart_reasons(bundle, code)
        upgrade = any(os.path.lexists(os.path.join(ext_dir(), p)) for p in bundle["packs"])
        done = _apply(code, bundle, "upload", "upgrade")
        shutil.rmtree(root, ignore_errors=True)
        _uninstalled_mark(bundle["packs"], False)
        loaded, errors, later = _activate(bundle, reasons)
    _audit("%s %s %s packs=%s restart=%s" % ("upgrade" if upgrade else "install", bundle["name"], bundle["version"],
                                            ",".join(bundle["packs"]), ",".join(later) or "-"))
    return _result(bundle, done, loaded, errors, later, "升级" if upgrade else "安装")


# ---------------------------------------------------------------- 卸载 / 回收站
def uninstall(pid):
    """卸载一个扩展包里的包：要先停用；代码进回收站，数据原地保留（和内置包、用户插件删除规则一致）。返回 (ok, msg)。"""
    base = ext_dir()
    if not _ext.ID_RE.fullmatch(pid or "") or not _ext._is_pack_dir(base, pid):
        return False, "没有这个扩展包"
    if _ext.enabled(pid):
        return False, "先停用再删除"
    with _lock:
        bundles = installed_bundles()
        own, m = _owner(pid, bundles)
        trash = _new_trash(own or pid, "uninstall")
        os.makedirs(os.path.join(trash, "code"))
        _move(os.path.join(base, pid), os.path.join(trash, "code", pid))
        moved_shared = []
        meta_b = {}
        if own:
            left = [p for p in (m.get("packs") or []) if p != pid]
            meta_b[own] = m
            if left:
                _write_json(_meta_path(own), dict(m, packs=left), mode=0o644)
            else:   # 这个扩展包的最后一个包也卸了：共享文件一起进回收站（别的扩展包也列了的留着）
                others = set(x for n, mm in bundles.items() if n != own for x in (mm.get("shared") or []))
                for x in m.get("shared") or []:
                    if x not in others and os.path.isfile(os.path.join(base, x)):
                        _move(os.path.join(base, x), os.path.join(trash, "code", x))
                        moved_shared.append(x)
                try:
                    os.unlink(_meta_path(own))
                except OSError:
                    pass
        _write_json(os.path.join(trash, "meta.json"), {
            "kind": "uninstall", "bundle": own, "at": int(time.time()),
            "version": str((m or {}).get("version") or _pack_manifest(os.path.join(trash, "code"), pid).get("version") or ""),
            "packs": [pid], "shared": moved_shared, "bundles": meta_b})
        _ext.unload_ext(pid)
        PENDING.pop(pid, None)
        _uninstalled_mark([pid], True)
        _ext._enabled_cache["map"] = None
        _prune_trash()
    _audit("uninstall %s（%s）" % (pid, own or "手动放入"))
    return True, "已删除：代码在回收站里，数据留在原处；回收站里点「恢复」可以装回来"


def _trash_entry(name):
    if not isinstance(name, str) or not TRASH_RE.fullmatch(name):
        return None, None
    p = os.path.join(trash_root(), name)
    m = _read_json(os.path.join(p, "meta.json"))
    if not isinstance(m, dict) or not os.path.isdir(os.path.join(p, "code")):
        return None, None
    return p, m


def trash_list():
    rows = []
    root = trash_root()
    try:
        names = sorted((n for n in os.listdir(root) if TRASH_RE.fullmatch(n)), reverse=True)
    except OSError:
        return rows
    kinds = {"uninstall": "卸载", "upgrade": "升级前的旧版", "replaced": "回退前的版本"}
    for n in names:
        p, m = _trash_entry(n)
        if not p:
            continue
        packs = [x for x in (m.get("packs") or []) if isinstance(x, str)]
        rows.append({"name": "ext:" + n, "id": str(m.get("bundle") or "")[:48],
                     "label": ("扩展包 %s（%s）" % (m.get("bundle") or "", "、".join(packs)))[:80] if m.get("bundle")
                     else ("扩展包（%s）" % "、".join(packs))[:80],
                     "at": int(m.get("at") or 0), "version": str(m.get("version") or "")[:40],
                     "with_data": False, "ext": True, "kind": str(m.get("kind") or ""),
                     "kind_text": kinds.get(m.get("kind"), ""), "packs": packs})
    return rows


def restore(name):
    """回收站里的扩展包代码放回去（回退到旧版 / 装回卸载的）。现在的版本先进回收站，所以还能再换回来。返回结果 dict。"""
    with _lock:
        p, m = _trash_entry(name)
        if not p:
            raise ExtError("回收站里没有这一项", status=404)
        code = os.path.join(p, "code")
        packs = [x for x in (m.get("packs") or []) if isinstance(x, str) and _ext.ID_RE.fullmatch(x)
                 and _ext._is_pack_dir(code, x)]
        shared = [x for x in (m.get("shared") or []) if isinstance(x, str) and SHARED_RE.fullmatch(x)
                  and os.path.isfile(os.path.join(code, x))]
        if not packs and not shared:
            raise ExtError("这一项里没有可以恢复的代码", status=404)
        bname = str(m.get("bundle") or "")
        old = (m.get("bundles") or {}).get(bname) if isinstance(m.get("bundles"), dict) else None
        if not NAME_RE.fullmatch(bname):
            bname = "manual"
        ver = str((old or {}).get("version") or m.get("version") or "0")
        ver = ver if VER_RE.fullmatch(ver) else "0"
        bundle = {"format": FORMAT, "format_version": FORMAT_VERSION, "api_version": _ext.PACK_API_VERSION,
                  "name": bname, "version": ver, "title": str((old or {}).get("title") or bname)[:40],
                  "desc": str((old or {}).get("desc") or "")[:300], "packs": packs, "shared": shared,
                  "built_at": str((old or {}).get("built_at") or ""), "source": str((old or {}).get("source") or ""),
                  "files": (old or {}).get("files") or []}
        if not packs:   # 只有共享文件（不太会有）：没有包可挂，元数据不写
            raise ExtError("这一项里只有共享文件，没有包", status=400)
        _check_conflicts(bundle)
        if old and isinstance(old.get("packs"), list):   # 同一个扩展包里现在还在的其他包也保留在记录里
            cur = installed_bundles().get(bname) or {}
            bundle["packs"] = packs + [x for x in (cur.get("packs") or []) if x not in packs]
            bundle["shared"] = shared + [x for x in (cur.get("shared") or []) if x not in shared]
        reasons = _restart_reasons({"packs": packs, "shared": shared}, code)
        done = _apply(code, dict(bundle, packs=packs, shared=shared), "restore", "replaced")
        if bundle["packs"] != packs or bundle["shared"] != shared:
            _write_json(_meta_path(bname), dict(bundle, installed_at=int(time.time()), how="restore"), mode=0o644)
        shutil.rmtree(p, ignore_errors=True)
        _uninstalled_mark(packs, False)
        loaded, errors, later = _activate({"packs": packs}, reasons)
    _audit("restore %s packs=%s restart=%s" % (name, ",".join(packs), ",".join(later) or "-"))
    out = _result(dict(bundle, title=bundle.get("title") or bname), done, loaded, errors, later, "恢复")
    out["msg"] = out["msg"].replace("已恢复", "已从回收站恢复")
    return out


def purge(name):
    with _lock:
        p, m = _trash_entry(name)
        if not p:
            return False, "回收站里没有这一项"
        shutil.rmtree(p, ignore_errors=True)
        if os.path.exists(p):
            return False, "没删干净，可能被占用，稍后再试"
    _audit("purge %s" % name)
    return True, ""


# ---------------------------------------------------------------- 插件页 / 状态
def decorate_rows(rows):
    """list_packs() 的行补上扩展包信息；装好了但要重启才加载的包补一行。"""
    bundles = installed_bundles()
    seen = set()
    for r in rows:
        if not r.get("ext"):
            continue
        seen.add(r["id"])
        own, m = _owner(r["id"], bundles)
        r["bundle"] = {"name": own, "version": str((m or {}).get("version") or ""),
                       "title": str((m or {}).get("title") or own)} if own else {"name": "", "version": "", "title": "手动放入"}
        if r["id"] in PENDING:
            r["restart"] = PENDING[r["id"]]
    for pid in sorted(PENDING):
        if pid in seen or pid in _ext.PACKS:
            continue
        mm = _pack_manifest(ext_dir(), pid)
        own, m = _owner(pid, bundles)
        rows.append({"id": pid, "name": str(mm.get("name") or pid)[:40], "desc": str(mm.get("desc") or "")[:300],
                     "version": str(mm.get("version") or "")[:40], "kind": "扩展包", "builtin": True, "removable": True,
                     "manager_group": "builtin", "ext": True, "status": "restart", "status_text": "重启后生效",
                     "problems": [], "last_error": "", "schedule": "", "last_run": 0, "stale": False,
                     "capabilities": [], "settings": [], "log": [], "provides": [], "restart": PENDING[pid],
                     "bundle": {"name": own, "version": str((m or {}).get("version") or ""),
                                "title": str((m or {}).get("title") or own or "手动放入")}})
    return rows


def status():
    bundles = installed_bundles()
    on_disk = ext_pack_ids()
    owned = set(p for m in bundles.values() for p in (m.get("packs") or []))
    return {"ok": True, "dir": ext_dir(), "trust_note": TRUST_NOTE,
            "bundles": [{"name": n, "version": str(m.get("version") or ""), "title": str(m.get("title") or n),
                         "packs": list(m.get("packs") or []), "shared": list(m.get("shared") or []),
                         "installed_at": int(m.get("installed_at") or 0)} for n, m in sorted(bundles.items())],
            "packs": on_disk, "manual": [p for p in on_disk if p not in owned],
            "loaded": sorted(p for p in _ext.PACKS if _ext.is_ext(p)),
            "pending": dict(PENDING), "conflicts": dict(_ext.EXT_CONFLICTS),
            "limits": {"archive": ARCHIVE_MAX, "unpacked": UNPACKED_MAX, "file": FILE_MAX, "files": FILES_MAX,
                       "ext": list(ALLOWED_EXT)}}


def after_restore(before_sig):
    """备份恢复（插件类）之后：扩展包代码有变化的，没加载过的当场加载，加载过且变了的要重启。返回 (restart, 说明)。"""
    _ext._ensure_ext_path()
    now = {p: _ext.tree_sig(os.path.join(ext_dir(), p)) for p in ext_pack_ids()}
    restart_ids, hot = [], []
    for pid, sig in now.items():
        if before_sig.get(pid) == sig and (pid in _ext.PACKS):
            continue
        if pid in _ext.PACKS and not _ext.is_ext(pid):
            continue
        if _mod_loaded(pid) and _ext.LOADED_SIG.get(pid) != sig:
            PENDING[pid] = "备份恢复换了代码"
            restart_ids.append(pid)
        elif pid not in _ext.PACKS:
            hot.append(pid)
    for x in os.listdir(ext_dir()) if os.path.isdir(ext_dir()) else []:
        if x.endswith(".py") and ("packs." + x[:-3]) in sys.modules \
                and _ext.LOADED_SHARED.get(x) and _ext.LOADED_SHARED[x] != _ext.file_sha(os.path.join(ext_dir(), x)):
            for pid in now:
                if pid not in restart_ids:
                    PENDING[pid] = "共享模块 %s 换了" % x
                    restart_ids.append(pid)
            hot = []
            break
    gone = [p for p in list(_ext.PACKS) if _ext.is_ext(p) and p not in now]
    for p in gone:   # 恢复后不在了的扩展包：撤掉登记
        _ext.unload_ext(p)
    if hot:
        _ext.load_ext(hot)
    note = ("扩展包 %s 的代码换了，重启服务后生效" % "、".join(sorted(restart_ids))) if restart_ids else ""
    return bool(restart_ids), note


def code_sig():
    """{扩展包 id: 指纹}，恢复前记一份。"""
    return {p: _ext.tree_sig(os.path.join(ext_dir(), p)) for p in ext_pack_ids()}
