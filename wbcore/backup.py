"""一键备份与恢复（2026-11-30）。

需求：「把导图、待办、工作记录、聊天、插件配置打成一个包下载，可以定时自动备份，换机器时上传就恢复」。

备份包 = 标准库 zipfile 写的 zip：
  manifest.json          格式名、版本、创建时间、应用提交号、类别统计、文件清单（路径 / 类别 / 大小 / sha256）
  files/<相对状态根的路径>  各文件原样（含字段级密钥的文件在不含密钥时已去掉密钥字段，见 FIELD_SECRETS）

「哪些路径算哪类」只看下面的登记表 CATEGORIES（白名单）：没登记的路径既不进备份、恢复时也一律不写。
插件可以声明自己的数据路径：
  - 第一方包 packs/<id>/manifest.json 写 "backup": [{"path": "history/", "category": "plugins", "secret": false}, …]
    （相对状态根；目录以 / 结尾；不能是内核已登记或保留的路径）
  - 用户插件 plugins/<id>/manifest.json 写 "backup": {"exclude": ["cache/", "*.tmp"], "secret": ["token.json"]}
    （相对 data/plugins/<id>/；exclude 不进备份，secret 归「密钥和登录信息」类）
  - 用户插件 settings 里 type=secret 的字段不含密钥时自动去掉（字段级）。

一致性：按类别拿各模块自己的文件锁（共享锁）把文件逐个复制到临时目录，放锁后再流式写进 zip；恢复时拿排他锁逐文件 rename，
任一步失败按日志倒序撤销。恢复前自动先备份一次当前状态（含密钥，只存本机 0600）。
备份目录 data/backups/（state 下）本身不进备份；文件 0600、目录 0700。
"""
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid
import zipfile
import zlib
from datetime import datetime

from wbcore import util as _util

FORMAT = "workbench-backup"
FORMAT_VERSION = 1
COPY_BUF = 1024 * 1024
CHUNK_MAX = 16 * 1024 * 1024          # 上传单块上限（Cloudflare 单请求 100MB，分块传）
CHUNK_SIZE = 8 * 1024 * 1024
MAX_MB_DEFAULT, MAX_MB_MIN, MAX_MB_MAX = 2048, 50, 20480   # 备份总大小（解压后）上限
RESERVE_BYTES = 512 * 1024 * 1024     # 磁盘至少还剩这么多
MAX_ENTRIES = 200000
MANIFEST_MAX = 64 * 1024 * 1024
BOMB_RATIO = 200                      # 单个条目压缩比超过它（且解压后 > 4MB）当解压炸弹
KEEP_DEFAULT, KEEP_MIN, KEEP_MAX = 7, 1, 60
PRE_RESTORE_KEEP = 5
LOCK_WAIT = 20.0
NAME_RE = re.compile(r"wb-backup-[0-9]{8}-[0-9]{6}-(manual|auto|pre-restore|agent)(-[0-9a-f]{4})?\.zip\Z")
UID_RE = re.compile(r"[0-9a-f]{32}\Z")
TRIGGERS = ("manual", "auto", "pre-restore", "agent")
TRIGGER_LABEL = {"manual": "手动", "auto": "自动", "pre-restore": "恢复前", "agent": "Agent"}

# ---------------------------------------------------------------- 登记表
# paths：相对状态根；以 / 结尾是目录（递归），含 * 的是同一层的通配，其余是单个文件。
# 「chat/」开头的路径实际落在 chat.CHAT_DIR（WB_CHAT_DIR 可改）。
# locks：复制 / 替换时要拿的模块文件锁（相对路径，同上）。
CATEGORIES = [
    {"id": "mindmap", "label": "思维导图", "unit": "张", "desc": "所有导图（含「最近删除」）、Agent 建议任务和撤销记录；旧版单份 mindmap.json 也认",
     "paths": ["data/mindmaps/", "data/mindmap.json", "data/mindmap_agent_tasks.json", "data/mindmap_agent_undo.json",
               "data/mindmap_undo/"], "locks": ["data/mindmap.lock"]},
    {"id": "todos", "label": "待办与日历", "unit": "条", "desc": "日历待办、日程提醒的已提醒记录",
     "paths": ["todos.json", "data/calendar_notified.json", "data/calendar_emitted.json"], "locks": ["todos.lock"]},
    {"id": "countdown", "label": "倒计时", "unit": "个", "desc": "首页倒计时（自定义项和隐藏的节日）",
     "paths": ["data/countdowns.json"]},
    {"id": "records", "label": "工作记录", "unit": "条", "desc": "工作记录档案", "paths": ["work_records.json"],
     "locks": ["work_records.lock"]},
    {"id": "notes", "label": "随手记", "unit": "篇", "desc": "随手记文章、分类、图片、插入的音视频、分享设置，以及首页便签",
     "paths": ["data/notes/", "notes.json"], "locks": ["notes.lock", "data/notes/cats.lock"]},
    {"id": "chat", "label": "聊天记录", "unit": "个会话", "desc": "单聊、群聊记录和聊天里发的文件",
     "paths": ["chat/history/", "chat/uploads/", "chat/groups.json", "chat/seq/", "chat/read/"],
     "locks": ["chat/history.lock"]},
    {"id": "agents", "label": "Agent 列表", "unit": "个", "desc": "Agent 名单和头像（令牌不在这里，在「密钥和登录信息」）",
     "paths": ["chat/agents.json", "avatar-*.png", "avatar-*.mp4"]},
    {"id": "plugins", "label": "插件", "unit": "个", "desc": "已安装插件和扩展包的代码、数据、版本，启停状态、授权、联动规则、内置插件参数",
     "paths": ["plugins/", "data/plugins/", "data/plugin_versions/", "data/plugins_state.json", "data/packs_settings.json",
               "data/cap_grants.json", "data/rules.json", "packs_ext/"]},
    {"id": "settings", "label": "设置", "unit": "项", "desc": "名称、城市、外部链接、导航、首页布局、播放器续播、音乐源（不含密码）、日程提醒、备份计划、公开页的应用名和联系邮箱",
     "paths": ["workbench.json", "data/nav_pins.json", "data/home_layout.json", "data/player_state.json", "data/music/sources.json", "notify.json",
               "qweather_host", "public_url.txt", "data/calendar_notify.json", "data/backup_settings.json", "data/public_info.json"]},
    {"id": "files", "label": "快传文件", "unit": "个文件", "desc": "文件快传里的文件和剪贴板，可能很大", "default": False,
     "big": True, "paths": ["data/files/"], "exclude": ["data/files/tmp/"]},
    {"id": "secrets", "label": "密钥和登录信息", "unit": "项", "secret": True, "default": False,
     "desc": "登录口令、Agent 令牌、音乐源凭据、推送密钥、插件密钥",
     "paths": ["auth.json", "agent_tokens.json", "navidrome.json", "qweather_key", "data/music/netease.json",
               "data/push_vapid.json", "data/push.json"]},
]
CAT_IDS = [c["id"] for c in CATEGORIES]
# 任何类别都不收（就算以后有人把它们登记进来）：会话、备份目录自己、草稿、缓存、壁纸
NEVER = ("sessions.json", "data/backups/", "plugins_draft/", "data/plugin_draft_archive/", "data/plugin_trash/",
         "data/packs_ext_trash/", "data/packs_ext_tmp/",   # 扩展包回收站 / 上传暂存（2026-12-04）
         "cache/", "bg_archive/", "agent-bus/", "chat/agent_tasks.json", "chat/typing/", "chat/stream/", "chat/quota.json")
_NEVER_BASE = re.compile(r"(.*\.(lock|tmp|part|log|log\.\d+|pyc)|\.wb-write-check.*|.*\.bad-\d+)\Z")
# 字段级密钥：这些文件按类别整份备份，不含密钥时去掉里面的密钥字段；恢复时保留当前的密钥字段
FIELD_SECRET_FILES = ("data/music/sources.json",)
_PLUGIN_SETTINGS_RE = re.compile(r"data/plugins/([A-Za-z0-9_\-]{1,64})/settings\.json\Z")
_PLUGIN_DATA_RE = re.compile(r"data/plugins/([A-Za-z0-9_\-]{1,64})/(.+)\Z")

_lock = threading.Lock()          # 同一时间只做一件事（备份 / 校验 / 恢复）
_job = {}                          # 当前或最近一次后台任务
_job_lock = threading.Lock()
_up_locks = {}
_sched = {"started": False}
_size_cache = {"at": 0.0, "data": None}


class BackupError(Exception):
    def __init__(self, msg, code=400):
        Exception.__init__(self, msg)
        self.code = code


# ---------------------------------------------------------------- 路径
def _state_root():
    return state_dir()


def _chat_dir():
    try:
        from wbcore import chat as _chat
        return _chat.CHAT_DIR
    except Exception:
        return os.path.join(_state_root(), "chat")


def _ext_dir():
    from wbcore.plugins import packs as ext
    return ext.ext_dir()


def abs_path(rel):
    """包里/登记表里的相对路径 -> 本机绝对路径（chat/ 落到 CHAT_DIR，packs_ext/ 落到扩展包目录）。"""
    if rel == "packs_ext" or rel.startswith("packs_ext/"):
        return os.path.join(_ext_dir(), *rel.split("/")[1:]) if rel != "packs_ext" else _ext_dir()
    if rel == "chat" or rel.startswith("chat/"):
        return os.path.join(_chat_dir(), *rel.split("/")[1:]) if rel != "chat" else _chat_dir()
    return os.path.join(_state_root(), *rel.split("/"))


def backups_dir():
    return os.path.join(_state_root(), "data", "backups")


def _ensure_dir(p, mode=0o700):
    os.makedirs(p, exist_ok=True)
    try:
        os.chmod(p, mode)
    except OSError:
        pass
    return p


def safe_rel(rel):
    """包里的路径是否安全：相对、没有 .. / 空段 / 反斜杠 / 盘符 / 控制字符。返回规范化的 rel 或 None。"""
    if not isinstance(rel, str) or not rel or len(rel) > 512:
        return None
    if "\\" in rel or "\x00" in rel or rel.startswith("/") or re.match(r"[A-Za-z]:", rel):
        return None
    if any(ord(c) < 32 or ord(c) == 127 for c in rel):
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return rel


# ---------------------------------------------------------------- 插件声明的路径
_extra_pack_manifests = []   # 校验 / 恢复备份时：备份包里 packs_ext/<id>/manifest.json 的声明也算（扩展包还没装到这台机器上时）


def _disk_ext_manifests(known):
    """扩展包目录里有、但这个进程还没加载的包（装了等重启、或刚恢复）的 manifest。"""
    out = []
    try:
        base = _ext_dir()
        names = sorted(os.listdir(base))
    except Exception:
        return out
    for d in names:
        if d in known or not re.fullmatch(r"[a-z][a-z0-9_]{1,31}", d):
            continue
        try:
            with open(os.path.join(base, d, "manifest.json"), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(m, dict):
            out.append((d, {"manifest": m}))
    return out


def _zip_pack_manifests(zf, declared):
    """备份包里扩展包的 manifest（只读，≤64KB），给 _pack_decls 用。"""
    out = []
    for rel in sorted(declared):
        if re.fullmatch(r"packs_ext/[a-z][a-z0-9_]{1,31}/manifest\.json", rel) and declared[rel].get("size", 0) <= 64 * 1024:
            try:
                m = json.loads(zf.read("files/" + rel).decode("utf-8"))
            except Exception:
                continue
            if isinstance(m, dict):
                out.append((rel.split("/")[1], {"manifest": m}))
    return out


def _pack_decls():
    """第一方包（内置 + 扩展包）manifest 的 "backup"：[(path, category, secret)]，只收安全的相对路径。"""
    out = []
    try:
        from wbcore.plugins import packs as ext
        items = list(ext.PACKS.items())
    except Exception:
        items = []
    items += _disk_ext_manifests(set(k for k, _ in items)) + list(_extra_pack_manifests)
    core = set(p for c in CATEGORIES for p in c["paths"])
    for pid, p in items:
        decl = ((p or {}).get("manifest") or {}).get("backup")
        if not isinstance(decl, list):
            continue
        for d in decl[:20]:
            if isinstance(d, str):
                d = {"path": d}
            if not isinstance(d, dict):
                continue
            path = d.get("path")
            rel = safe_rel(path.rstrip("/")) if isinstance(path, str) else None
            if not rel or path in core or _never(path) or rel.split("/")[0] in ("chat", "packs_ext"):
                continue
            cat = d.get("category") or "plugins"
            if cat not in CAT_IDS or cat == "files":
                cat = "plugins"
            out.append((path if path.endswith("/") else rel, "secrets" if d.get("secret") is True else cat))
    return out


_plugin_decl_cache = {}
_extra_plugin_roots = []   # 恢复时：暂存目录里新插件的 manifest 也算（插件文件夹当前不在时，它声明的密钥文件也不被当成普通数据）


def _plugin_decl(pid, root=None):
    """用户插件 manifest 的 "backup"：{"exclude": [...], "secret": [...]}（相对 data/plugins/<id>/）。"""
    path = os.path.join(root or abs_path("plugins"), pid, "manifest.json")
    try:
        st = os.stat(path)
        sig = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return {"exclude": [], "secret": [], "settings_secret": []}
    hit = _plugin_decl_cache.get(path)
    if hit and hit[0] == sig:
        return hit[1]
    out = {"exclude": [], "secret": [], "settings_secret": []}
    try:
        with open(path, encoding="utf-8") as f:
            m = json.load(f)
        b = m.get("backup") if isinstance(m, dict) else None
        if isinstance(b, dict):
            for k in ("exclude", "secret"):
                v = b.get(k)
                if isinstance(v, list):
                    out[k] = [x for x in v[:30] if isinstance(x, str) and x and len(x) <= 200 and ".." not in x]
        for s in (m.get("settings") or []) if isinstance(m, dict) else []:
            if isinstance(s, dict) and s.get("type") == "secret" and isinstance(s.get("name"), str):
                out["settings_secret"].append(s["name"])
    except Exception:
        pass
    _plugin_decl_cache[path] = (sig, out)
    return out


def _pat_hit(pats, sub):
    for p in pats:
        if p.endswith("/"):
            if sub.startswith(p):
                return True
        elif fnmatch.fnmatchcase(sub, p) or fnmatch.fnmatchcase(sub.rsplit("/", 1)[-1], p):
            return True
    return False


# ---------------------------------------------------------------- 分类
def _never(rel):
    for n in NEVER:
        if rel == n.rstrip("/") or (n.endswith("/") and rel.startswith(n)):
            return True
    return bool(_NEVER_BASE.fullmatch(rel.rsplit("/", 1)[-1])) or "/__pycache__/" in "/" + rel


def _match(pat, rel):
    if pat.endswith("/"):
        return rel.startswith(pat)
    if "*" in pat:
        if pat.count("/") != rel.count("/"):
            return False
        return fnmatch.fnmatchcase(rel, pat)
    return rel == pat


def registry():
    """登记表 + 插件声明（只读副本）。"""
    regs = [dict(c, paths=list(c["paths"]), exclude=list(c.get("exclude") or [])) for c in CATEGORIES]
    by = {c["id"]: c for c in regs}
    for path, cat in _pack_decls():
        by[cat]["paths"].append(path)
    try:
        from wbcore.plugins import packs as ext
        kids = [it["id"] for it in ext.items("api_key", all_packs=True)]
    except Exception:
        kids = []
    for kid in kids:
        if isinstance(kid, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,64}", kid) and kid not in by["secrets"]["paths"]:
            by["secrets"]["paths"].append(kid)
    return regs


def classify(rel, regs=None, plugin_root=None):
    """相对路径属于哪一类；不认识 / 永远不收的返回 None。"""
    if not safe_rel(rel) or _never(rel):
        return None
    regs = regs or registry()
    m = _PLUGIN_DATA_RE.fullmatch(rel)
    if m:
        for root in [plugin_root] + list(_extra_plugin_roots):
            d = _plugin_decl(m.group(1), root)
            if _pat_hit(d["exclude"], m.group(2)):
                return None
            if _pat_hit(d["secret"], m.group(2)):
                return "secrets"
    for c in regs:
        if any(_match(p, rel) for p in c["paths"]) and not any(_match(p, rel) for p in c.get("exclude") or ()):
            return c["id"]
    return None


def _walk_pattern(pat):
    """登记的一个路径 -> 现有的普通文件的相对路径（不跟符号链接）。"""
    out = []
    if pat.endswith("/"):
        base = abs_path(pat.rstrip("/"))
        if not os.path.isdir(base) or os.path.islink(base):
            return out
        for root, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            relroot = os.path.relpath(root, base).replace(os.sep, "/")
            for n in files:
                fp = os.path.join(root, n)
                try:
                    st = os.lstat(fp)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                out.append(pat + (n if relroot == "." else relroot + "/" + n))
    elif "*" in pat:
        parent, _, leaf = pat.rpartition("/")
        d = abs_path(parent) if parent else _state_root()
        try:
            names = os.listdir(d)
        except OSError:
            names = []
        for n in sorted(names):
            if fnmatch.fnmatchcase(n, leaf):
                try:
                    if stat.S_ISREG(os.lstat(os.path.join(d, n)).st_mode):
                        out.append((parent + "/" if parent else "") + n)
                except OSError:
                    pass
    else:
        try:
            if stat.S_ISREG(os.lstat(abs_path(pat)).st_mode):
                out.append(pat)
        except OSError:
            pass
    return out


def current_files(cats=None, regs=None):
    """{类别: [相对路径]}：本机现有的、属于这些类别的文件。"""
    regs = regs or registry()
    want = set(cats or CAT_IDS)
    out = {c: [] for c in want}
    seen = set()
    for c in regs:
        for p in c["paths"]:
            for rel in _walk_pattern(p):
                if rel in seen:
                    continue
                seen.add(rel)
                cid = classify(rel, regs)
                if cid in want:
                    out[cid].append(rel)
    for v in out.values():
        v.sort()
    return out


def category_sizes(max_age=60):
    """各类别现在的大小（设置页提示体积用），缓存 max_age 秒。"""
    now = time.time()
    if _size_cache["data"] is not None and now - _size_cache["at"] < max_age:
        return _size_cache["data"]
    out = {}
    for cid, rels in current_files().items():
        n = 0
        for r in rels:
            try:
                n += os.path.getsize(abs_path(r))
            except OSError:
                pass
        out[cid] = {"files": len(rels), "bytes": n}
    _size_cache.update(at=now, data=out)
    return out


# ---------------------------------------------------------------- 字段级密钥
def _music_secret_keys():
    try:
        from wbcore import music as _music
        return {t: [f["key"] for f in cls.FIELDS if f.get("secret")] for t, cls in _music._types().items()}
    except Exception:
        return {"subsonic": ["apiKey", "password"], "jellyfin": ["api_key", "password"], "netease": []}


def field_secret_kind(rel):
    if rel in FIELD_SECRET_FILES:
        return "music"
    m = _PLUGIN_SETTINGS_RE.fullmatch(rel)
    if m:
        return "plugin:" + m.group(1)
    return None


def _strip_secrets(kind, data, extra_keys=()):
    """去掉密钥字段，返回 (新数据, 去掉了几个)。"""
    n = 0
    if kind == "music":
        keys = _music_secret_keys()
        if isinstance(data, dict) and isinstance(data.get("sources"), list):
            for s in data["sources"]:
                if isinstance(s, dict):
                    for k in keys.get(s.get("type"), ()):
                        if k in s:
                            s.pop(k)
                            n += 1
        return data, n
    if isinstance(data, dict):
        for k in set(extra_keys):
            if k in data:
                data.pop(k)
                n += 1
    return data, n


def _secret_fields(kind, data, extra_keys=()):
    """当前文件里的密钥字段：music -> {源 id: {字段: 值}}；插件 -> {字段: 值}。"""
    if kind == "music":
        keys = _music_secret_keys()
        out = {}
        if isinstance(data, dict) and isinstance(data.get("sources"), list):
            for s in data["sources"]:
                if isinstance(s, dict) and s.get("id"):
                    got = {k: s[k] for k in keys.get(s.get("type"), ()) if k in s}
                    if got:
                        out[str(s["id"])] = (s.get("type"), got)
        return out
    return {k: data[k] for k in set(extra_keys) if isinstance(data, dict) and k in data}


def _merge_secrets(kind, data, cur):
    if kind == "music":
        if isinstance(data, dict) and isinstance(data.get("sources"), list):
            for s in data["sources"]:
                if isinstance(s, dict) and str(s.get("id")) in cur and cur[str(s["id"])][0] == s.get("type"):
                    s.update(cur[str(s["id"])][1])
        return data
    if isinstance(data, dict):
        data.update(cur)
    return data


def _plugin_secret_keys(pid, roots=()):
    keys = set()
    for r in roots or (None,):
        keys |= set(_plugin_decl(pid, r)["settings_secret"])
    return keys


# ---------------------------------------------------------------- 锁
class _Locks(object):
    """按固定顺序拿几把模块文件锁（共享或排他），等不到 LOCK_WAIT 秒就报错。"""

    def __init__(self, rels, exclusive=False):
        self.rels = sorted(set(rels or ()))
        self.exclusive = exclusive
        self.fs = []

    def __enter__(self):
        mode = fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH
        try:
            for rel in self.rels:
                p = abs_path(rel)
                d = os.path.dirname(p)
                if not os.path.isdir(d):
                    continue
                fd = os.open(p, os.O_RDWR | os.O_CREAT, 0o600)
                f = os.fdopen(fd, "r+")
                self.fs.append(f)
                end = time.time() + LOCK_WAIT
                while True:
                    try:
                        fcntl.flock(f, mode | fcntl.LOCK_NB)
                        break
                    except (BlockingIOError, OSError):
                        if time.time() > end:
                            raise BackupError("「%s」正在写入，等了 %d 秒还没写完，请稍后再试" % (rel, LOCK_WAIT), 409)
                        time.sleep(0.05)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *a):
        for f in reversed(self.fs):
            try:
                fcntl.flock(f, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                f.close()
            except OSError:
                pass
        self.fs = []
        return False


# ---------------------------------------------------------------- 设置与状态
def _settings_file():
    return os.path.join(_state_root(), "data", "backup_settings.json")


def _state_file():
    return os.path.join(backups_dir(), "state.json")


AUTO_DEFAULT = {"enabled": True, "freq": "daily", "time": "03:30", "weekday": 0, "keep": KEEP_DEFAULT,
                "include_files": False, "include_secrets": False, "push_on_fail": False}


_CAT_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
AUTO_CATS_MAX = 64


def category_ids():
    """已登记的类别 id（登记表 + 第一方包 / 插件声明之后；包声明只往已有类别里加路径，不新增类别）。"""
    return [c["id"] for c in registry()]


def _cats_from(v, ids):
    """把 categories / known 之类的列表规范成「已登记的 id、按登记顺序、去重」；未知 id 丢弃。"""
    if not isinstance(v, list):
        return []
    got = set(x for x in v[:AUTO_CATS_MAX] if isinstance(x, str))
    return [c for c in ids if c in got]


def settings():
    d = _util.read_json_cached(_settings_file(), {}) or {}
    a = d.get("auto") if isinstance(d.get("auto"), dict) else {}
    out = dict(AUTO_DEFAULT)
    for k, v in a.items():
        if k in out and type(v) is type(out[k]):
            out[k] = v
    # 2026-12-04 自动备份自选类别：有 categories 时按它备（include_files / include_secrets 跟着它算）；
    # known = 保存时所有类别 id 的快照，以后新登记、不在 known 里的 default 类自动包含。没有 categories = 旧行为。
    if isinstance(a.get("categories"), list):
        ids = category_ids()
        out["categories"] = _cats_from(a["categories"], ids)
        kn = a.get("known")
        if isinstance(kn, list):
            out["known"] = [x for x in kn[:AUTO_CATS_MAX] if isinstance(x, str) and _CAT_ID_RE.fullmatch(x)]
        else:
            out["known"] = list(ids)       # 手写的文件没有快照：按字面意思，不自动加
        out["include_files"] = "files" in out["categories"]
        out["include_secrets"] = "secrets" in out["categories"]
    if out["freq"] not in ("daily", "weekly"):
        out["freq"] = "daily"
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", out["time"]):
        out["time"] = AUTO_DEFAULT["time"]
    out["weekday"] = min(6, max(0, out["weekday"]))
    out["keep"] = min(KEEP_MAX, max(KEEP_MIN, out["keep"]))
    mx = d.get("max_mb")
    mx = mx if isinstance(mx, int) and not isinstance(mx, bool) else MAX_MB_DEFAULT
    return {"auto": out, "max_mb": min(MAX_MB_MAX, max(MAX_MB_MIN, mx)), "armed_at": int(d.get("armed_at") or 0)}


def save_settings(payload):
    """POST /api/backup/settings：{auto:{enabled, freq, time, weekday, keep, include_files, include_secrets, push_on_fail,
    categories?}, max_mb}。categories：自动备份备哪些类别（未知 id 丢弃，全空 400；null = 回到旧的默认类全备）。"""
    if not isinstance(payload, dict):
        raise BackupError("格式不对")
    cur = settings()
    a = dict(cur["auto"])
    src = payload.get("auto") if isinstance(payload.get("auto"), dict) else {}
    for k in ("enabled", "include_files", "include_secrets", "push_on_fail"):
        if k in src:
            if not isinstance(src[k], bool):
                raise BackupError("%s 要是开或关" % k)
            a[k] = src[k]
    if "categories" in src:
        v = src["categories"]
        if v is None:                       # 回到旧行为：默认类全备 + include_files / include_secrets
            a.pop("categories", None)
            a.pop("known", None)
        else:
            if not isinstance(v, list) or len(v) > AUTO_CATS_MAX or not all(isinstance(x, str) and len(x) <= 64 for x in v):
                raise BackupError("categories 要是类别 id 列表")
            ids = category_ids()
            cats = _cats_from(v, ids)       # 未知 id 丢弃
            if not cats:
                raise BackupError("至少选一项")
            a["categories"], a["known"] = cats, list(ids)
    elif "categories" in a and ("include_files" in src or "include_secrets" in src):
        # 旧客户端只发两个勾：在已选类别上加 / 去快传、密钥
        cats = list(a["categories"])
        for k, cid in (("include_files", "files"), ("include_secrets", "secrets")):
            if k in src:
                cats = [c for c in cats if c != cid] + ([cid] if src[k] else [])
        cats = _cats_from(cats, category_ids())
        if not cats:
            raise BackupError("至少选一项")
        a["categories"] = cats
    if "categories" in a:
        a["include_files"] = "files" in a["categories"]
        a["include_secrets"] = "secrets" in a["categories"]
    if "freq" in src:
        if src["freq"] not in ("daily", "weekly"):
            raise BackupError("频率只能是每天或每周")
        a["freq"] = src["freq"]
    if "time" in src:
        if not isinstance(src["time"], str) or not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", src["time"]):
            raise BackupError("时间要写成 HH:MM")
        a["time"] = src["time"]
    for k, lo, hi in (("weekday", 0, 6), ("keep", KEEP_MIN, KEEP_MAX)):
        if k in src:
            v = src[k]
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise BackupError("%s 要是 %d–%d 的整数" % ("星期" if k == "weekday" else "保留份数", lo, hi))
            a[k] = v
    out = {"auto": a, "max_mb": cur["max_mb"], "armed_at": int(time.time())}
    if "max_mb" in payload:
        v = payload["max_mb"]
        if isinstance(v, bool) or not isinstance(v, int) or not MAX_MB_MIN <= v <= MAX_MB_MAX:
            raise BackupError("大小上限要是 %d–%d MB" % (MAX_MB_MIN, MAX_MB_MAX))
        out["max_mb"] = v
    _util.atomic_write_json(_settings_file(), out, mode=0o600, indent=1, makedirs=True)
    prune()
    return settings()


def _load_state():
    d = _util._load_json_file(_state_file(), {})
    return d if isinstance(d, dict) else {}


def _save_state(d):
    _ensure_dir(backups_dir())
    _util.atomic_write_json(_state_file(), d, mode=0o600, indent=1, makedirs=True)


def _update_state(**kw):
    d = _load_state()
    d.update(kw)
    _save_state(d)
    return d


# ---------------------------------------------------------------- 应用版本
_app_ver = {}


def app_version():
    if "v" in _app_ver:
        return _app_ver["v"]
    v = {"commit": os.environ.get("WB_BUILD", "").strip()[:40]}
    if not v["commit"]:
        try:
            r = subprocess.run(["git", "-C", BASE, "rev-parse", "--short=12", "HEAD"], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, timeout=3)
            if r.returncode == 0:
                v["commit"] = r.stdout.decode("ascii", "replace").strip()[:40]
        except Exception:
            pass
    _app_ver["v"] = v
    return v


# ---------------------------------------------------------------- 磁盘
def disk_free(path=None):
    return shutil.disk_usage(path or _ensure_dir(backups_dir())).free


def _check_disk(need, what="备份"):
    try:
        free = disk_free()
    except OSError:
        raise BackupError("读不到磁盘剩余空间，先不%s" % what, 507)
    if free - need < RESERVE_BYTES:
        raise BackupError("服务器磁盘空间不够：剩余 %s，这次%s大约要 %s，还要留 %s 余量" % (
            _util.human_size(free), what, _util.human_size(need), _util.human_size(RESERVE_BYTES)), 507)


# ---------------------------------------------------------------- 条目统计（预览用）
def _json_len(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return 0
    if isinstance(d, list):
        return len(d)
    if isinstance(d, dict):
        for k in ("items", "todos", "sources", "records"):
            if isinstance(d.get(k), list):
                return len(d[k])
        return len(d)
    return 0


def _count_items(cid, rels, root):
    """root 是这些 rel 的实际所在目录根（暂存目录）。"""
    try:
        p = lambda r: os.path.join(root, *r.split("/"))  # noqa: E731
        if cid == "mindmap":
            n = len([r for r in rels if re.fullmatch(r"data/mindmaps/[^/]+\.json", r)])
            return n or (1 if "data/mindmap.json" in rels else 0)
        if cid == "todos":
            return _json_len(p("todos.json")) if "todos.json" in rels else 0
        if cid == "countdown":
            return _json_len(p("data/countdowns.json")) if "data/countdowns.json" in rels else 0
        if cid == "records":
            return _json_len(p("work_records.json")) if "work_records.json" in rels else 0
        if cid == "notes":
            return len([r for r in rels if re.fullmatch(r"data/notes/items/[^/]+\.json", r)])
        if cid == "chat":
            return len([r for r in rels if re.fullmatch(r"chat/history/[^/]+\.json", r)])
        if cid == "agents":
            return _json_len(p("chat/agents.json")) if "chat/agents.json" in rels else 0
        if cid == "plugins":
            return len(set(r.split("/")[1] for r in rels if r.startswith("plugins/") and r.count("/") >= 2)) + \
                len(set(r.split("/")[1] for r in rels if r.startswith("packs_ext/") and r.count("/") >= 2
                        and not r.startswith("packs_ext/_bundles/")))
    except Exception:
        pass
    return len(rels)


# ---------------------------------------------------------------- 生成
_STORED_EXT = (".zip", ".gz", ".tgz", ".xz", ".bz2", ".7z", ".rar", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".mp3",
               ".mp4", ".m4a", ".aac", ".ogg", ".opus", ".webm", ".mov", ".heic", ".avif", ".flac", ".pdf", ".docx",
               ".xlsx", ".pptx")


def _new_name(trigger):
    t = time.strftime("%Y%m%d-%H%M%S")
    name = "wb-backup-%s-%s.zip" % (t, trigger)
    if os.path.exists(os.path.join(backups_dir(), name)):
        name = "wb-backup-%s-%s-%s.zip" % (t, trigger, uuid.uuid4().hex[:4])
    return name


def _copy_file(src, dst, limit):
    """一致性复制：读到暂存文件，同时算 sha256。返回 (大小, sha256)。"""
    h = hashlib.sha256()
    n = 0
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
        while True:
            b = fi.read(COPY_BUF)
            if not b:
                break
            n += len(b)
            if n > limit:
                raise BackupError("备份超过大小上限 %s（可在设置里调大，或不勾选快传文件）" % _util.human_size(limit), 413)
            h.update(b)
            fo.write(b)
    return n, h.hexdigest()


def create(cats=None, include_secrets=False, include_files=False, trigger="manual", progress=None):
    """生成一个备份，返回清单摘要（含 name）。cats 为空 = 默认类别（按勾选再加快传 / 密钥）。"""
    if trigger not in TRIGGERS:
        trigger = "manual"
    if cats:
        bad = [c for c in cats if c not in CAT_IDS]
        if bad:
            raise BackupError("不认识的类别：%s" % ", ".join(bad[:5]))
        want = [c for c in CAT_IDS if c in cats]
    else:
        want = [c["id"] for c in CATEGORIES if c.get("default", True)]
    if include_files and "files" not in want:
        want.append("files")
    if include_secrets and "secrets" not in want:
        want.append("secrets")
    if not include_secrets:
        want = [c for c in want if c != "secrets"]
    if not include_files and not cats:
        want = [c for c in want if c != "files"]
    want = [c for c in CAT_IDS if c in want]
    secrets_on = "secrets" in want
    limit = settings()["max_mb"] * 1024 * 1024
    regs = registry()
    reg_by = {c["id"]: c for c in regs}
    bdir = _ensure_dir(backups_dir())
    files_now = current_files(want, regs)
    est = 0
    for rels in files_now.values():
        for r in rels:
            try:
                est += os.path.getsize(abs_path(r))
            except OSError:
                pass
    if est > limit:
        raise BackupError("要备份的内容有 %s，超过上限 %s（可在设置里调大，或不勾选快传文件）" % (
            _util.human_size(est), _util.human_size(limit)), 413)
    _check_disk(est)
    work = _ensure_dir(os.path.join(bdir, ".work-" + uuid.uuid4().hex[:12]))
    name = _new_name(trigger)
    part = os.path.join(bdir, name + ".part")
    entries, sanitized, cats_info, total = [], [], {}, 0
    try:
        zf = zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True)
        try:
            os.chmod(part, 0o600)
            for i, cid in enumerate(want):
                if progress:
                    progress("正在备份：%s（%d/%d）" % (reg_by[cid]["label"], i + 1, len(want)))
                stage = _ensure_dir(os.path.join(work, cid))
                got = []
                with _Locks(reg_by[cid].get("locks"), exclusive=False):
                    for rel in current_files([cid], regs)[cid]:
                        dst = os.path.join(stage, *rel.split("/"))
                        _ensure_dir(os.path.dirname(dst))
                        try:
                            size, sha = _copy_file(abs_path(rel), dst, limit - total)
                        except FileNotFoundError:
                            continue          # 复制前一刻被删了：跳过
                        kind = field_secret_kind(rel)
                        if kind and not secrets_on:
                            try:
                                with open(dst, encoding="utf-8") as f:
                                    data = json.load(f)
                                keys = _plugin_secret_keys(kind[7:]) if kind.startswith("plugin:") else ()
                                data, n = _strip_secrets("music" if kind == "music" else "plugin", data, keys)
                                if n:
                                    raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
                                    with open(dst, "wb") as f:
                                        f.write(raw)
                                    size, sha = len(raw), hashlib.sha256(raw).hexdigest()
                                    sanitized.append(rel)
                            except (ValueError, OSError):
                                pass
                        total += size
                        got.append((rel, size, sha, int(os.path.getmtime(dst))))
                cats_info[cid] = {"label": reg_by[cid]["label"], "unit": reg_by[cid].get("unit", "项"), "files": len(got),
                                  "bytes": sum(g[1] for g in got),
                                  "items": _count_items(cid, [g[0] for g in got], stage)}
                for rel, size, sha, mt in got:
                    src = os.path.join(stage, *rel.split("/"))
                    zi = zipfile.ZipInfo("files/" + rel, date_time=time.localtime(max(mt, 315532800))[:6])
                    zi.compress_type = zipfile.ZIP_STORED if rel.lower().endswith(_STORED_EXT) else zipfile.ZIP_DEFLATED
                    zi.external_attr = (stat.S_IFREG | 0o600) << 16
                    with open(src, "rb") as fi, zf.open(zi, "w", force_zip64=size > 0x7FFFFFFF) as fo:
                        while True:
                            b = fi.read(COPY_BUF)
                            if not b:
                                break
                            fo.write(b)
                    entries.append({"path": rel, "cat": cid, "size": size, "sha256": sha, "mtime": mt})
                shutil.rmtree(stage, ignore_errors=True)
            man = {"format": FORMAT, "version": FORMAT_VERSION, "created": datetime.now().astimezone().isoformat(timespec="seconds"),
                   "created_ts": int(time.time()), "created_ms": int(time.time() * 1000), "trigger": trigger, "app": app_version(),
                   "include_secrets": secrets_on, "include_files": "files" in want, "categories": cats_info,
                   "sanitized": sanitized, "total_bytes": total, "files": entries}
            zi = zipfile.ZipInfo("manifest.json", date_time=time.localtime()[:6])
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (stat.S_IFREG | 0o600) << 16
            zf.writestr(zi, json.dumps(man, ensure_ascii=False, indent=1))
        finally:
            zf.close()
        with open(part, "rb") as f:
            os.fsync(f.fileno())
        final = os.path.join(bdir, name)
        os.replace(part, final)
        os.chmod(final, 0o600)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    _size_cache["data"] = None
    prune()
    return _summary(name, man)


def _summary(name, man):
    try:
        size = os.path.getsize(os.path.join(backups_dir(), name))
    except OSError:
        size = 0
    cats = man.get("categories") if isinstance(man.get("categories"), dict) else {}
    cms = man.get("created_ms") if isinstance(man.get("created_ms"), int) else (man.get("created_ts") or 0) * 1000
    return {"name": name, "size": size, "created": man.get("created_ts") or 0, "created_ms": cms, "trigger": man.get("trigger") or "",
            "trigger_label": TRIGGER_LABEL.get(man.get("trigger"), ""), "include_secrets": bool(man.get("include_secrets")),
            "include_files": bool(man.get("include_files")), "app": man.get("app") or {},
            "categories": [dict(id=k, **{kk: v.get(kk) for kk in ("label", "unit", "files", "bytes", "items")})
                           for k, v in cats.items() if isinstance(v, dict)]}


def _read_manifest_quick(path):
    try:
        with zipfile.ZipFile(path) as zf:
            zi = zf.getinfo("manifest.json")
            if zi.file_size > MANIFEST_MAX:
                return None
            d = json.loads(zf.read(zi).decode("utf-8"))
            return d if isinstance(d, dict) else None
    except Exception:
        return None


_list_cache = {}


def list_backups():
    """备份历史（新的在前）。清单按文件签名缓存。"""
    try:
        names = [n for n in os.listdir(backups_dir()) if NAME_RE.fullmatch(n)]
    except FileNotFoundError:
        names = []
    out = []
    for n in names:
        p = os.path.join(backups_dir(), n)
        try:
            st = os.stat(p)
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        hit = _list_cache.get(n)
        if not hit or hit[0] != sig:
            man = _read_manifest_quick(p) or {}
            hit = (sig, _summary(n, man), bool(man))
            _list_cache[n] = hit
        row = dict(hit[1])
        row["size"] = st.st_size
        row["ok"] = hit[2]
        if not row["created"]:
            row["created"] = int(st.st_mtime)
            row["created_ms"] = int(st.st_mtime * 1000)
        out.append(row)
    out.sort(key=lambda r: (r["created_ms"], r["name"]), reverse=True)
    return out


def prune():
    """自动备份只留 keep 份，恢复前备份只留 PRE_RESTORE_KEEP 份；手动 / Agent 的不自动删。"""
    keep = settings()["auto"]["keep"]
    rows = list_backups()
    gone = []
    for trig, k in (("auto", keep), ("pre-restore", PRE_RESTORE_KEEP)):
        mine = [r for r in rows if r["trigger"] == trig or (not r["trigger"] and ("-%s." % trig) in r["name"])]
        for r in mine[k:]:
            try:
                os.remove(os.path.join(backups_dir(), r["name"]))
                gone.append(r["name"])
            except OSError:
                pass
    return gone


def delete_backup(name):
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise BackupError("备份名不对")
    p = os.path.join(backups_dir(), name)
    if not os.path.isfile(p):
        raise BackupError("这个备份不在了", 404)
    os.remove(p)
    _list_cache.pop(name, None)


def backup_path(name):
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        return None
    p = os.path.join(backups_dir(), name)
    return p if os.path.isfile(p) and not os.path.islink(p) else None


# ---------------------------------------------------------------- 校验
def inspect(path, verify=True):
    """校验一个备份包，返回预览 dict；不合格抛 BackupError（人话）。

    查：是 zip、有 manifest（格式 / 版本）、条目名安全（无绝对路径 / .. / 反斜杠 / 符号链接 / 重复）、
    每个条目都在清单里且大小一致、总大小不超上限、压缩比不像炸弹；verify=True 时逐个流式算 sha256（读到声明大小为止）。"""
    limit = settings()["max_mb"] * 1024 * 1024
    try:
        if os.path.getsize(path) > limit:
            raise BackupError("文件超过上限 %s" % _util.human_size(limit), 413)
        zf = zipfile.ZipFile(path)
    except BackupError:
        raise
    except (zipfile.BadZipFile, OSError, ValueError):
        raise BackupError("不是有效的 zip 备份文件")
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise BackupError("包里的条目太多（%d）" % len(infos))
        try:
            mi = zf.getinfo("manifest.json")
        except KeyError:
            raise BackupError("包里没有 manifest.json，不是工作台的备份")
        if mi.file_size > MANIFEST_MAX:
            raise BackupError("manifest.json 太大")
        try:
            man = json.loads(zf.read(mi).decode("utf-8"))
        except Exception:
            raise BackupError("manifest.json 读不了")
        if not isinstance(man, dict) or man.get("format") != FORMAT:
            raise BackupError("不是工作台的备份（manifest 格式不对）")
        ver = man.get("version")
        if isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
            raise BackupError("备份版本号不对")
        if ver > FORMAT_VERSION:
            raise BackupError("这个备份来自更新版本的工作台（格式 v%d），请先升级工作台再恢复" % ver)
        files = man.get("files")
        if not isinstance(files, list):
            raise BackupError("manifest 里没有文件清单")
        declared = {}
        for f in files:
            if not isinstance(f, dict):
                raise BackupError("manifest 文件清单格式不对")
            rel = safe_rel(f.get("path"))
            if not rel:
                raise BackupError("包里有不安全的路径：%r" % (str(f.get("path"))[:120],))
            size = f.get("size")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise BackupError("%s 的大小不对" % rel)
            if not isinstance(f.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", f["sha256"]):
                raise BackupError("%s 的 sha256 不对" % rel)
            if rel in declared:
                raise BackupError("清单里 %s 重复了" % rel)
            declared[rel] = f
        seen, total = set(), 0
        for zi in infos:
            nm = zi.filename
            if nm == "manifest.json":
                continue
            if nm.endswith("/"):
                if not safe_rel(nm.rstrip("/")):
                    raise BackupError("包里有不安全的路径：%r" % nm[:120])
                continue
            mode = (zi.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise BackupError("包里有符号链接：%s" % nm[:120])
            if stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                raise BackupError("包里有特殊文件：%s" % nm[:120])
            if not nm.startswith("files/") or not safe_rel(nm[6:]):
                raise BackupError("包里有不安全的路径：%r" % nm[:120])
            rel = nm[6:]
            if rel in seen:
                raise BackupError("包里 %s 重复了" % rel)
            seen.add(rel)
            if rel not in declared:
                raise BackupError("包里的 %s 不在清单里" % rel)
            if zi.file_size != declared[rel]["size"]:
                raise BackupError("%s 的大小和清单不一致" % rel)
            if zi.flag_bits & 0x1:
                raise BackupError("不支持加密的 zip")
            total += zi.file_size
            if total > limit:
                raise BackupError("解压后超过上限 %s" % _util.human_size(limit), 413)
            if zi.file_size > 4 * 1024 * 1024 and zi.file_size > BOMB_RATIO * max(1, zi.compress_size):
                raise BackupError("%s 的压缩比异常（疑似解压炸弹）" % rel)
        missing = [r for r in declared if r not in seen]
        if missing:
            raise BackupError("清单里的 %s 在包里找不到" % missing[0])
        _extra_pack_manifests[:] = _zip_pack_manifests(zf, declared)
        try:
            regs = registry()
        finally:
            _extra_pack_manifests[:] = []
        by_cat, unknown = {}, []
        for rel in sorted(declared):
            cid = classify(rel, regs)
            if not cid:
                unknown.append(rel)
                continue
            by_cat.setdefault(cid, []).append(rel)
        if verify:
            for rel in declared:
                _verify_entry(zf, "files/" + rel, declared[rel])
    reg_by = {c["id"]: c for c in regs}
    mcats = man.get("categories") if isinstance(man.get("categories"), dict) else {}
    cats = []
    for cid in CAT_IDS:
        rels = by_cat.get(cid)
        if not rels:
            continue
        mc = mcats.get(cid) if isinstance(mcats.get(cid), dict) else {}
        items = mc.get("items")
        cats.append({"id": cid, "label": reg_by[cid]["label"], "unit": reg_by[cid].get("unit", "项"),
                     "files": len(rels), "bytes": sum(declared[r]["size"] for r in rels),
                     "items": items if isinstance(items, int) and not isinstance(items, bool) else len(rels),
                     "secret": bool(reg_by[cid].get("secret"))})
    return {"format": FORMAT, "version": ver, "created": man.get("created_ts") if isinstance(man.get("created_ts"), int) else 0,
            "created_text": str(man.get("created") or "")[:40], "trigger": str(man.get("trigger") or "")[:20],
            "app": {"commit": str((man.get("app") or {}).get("commit") or "")[:40]} if isinstance(man.get("app"), dict) else {},
            "include_secrets": "secrets" in by_cat, "categories": cats, "total_bytes": total,
            "sanitized": [s for s in (man.get("sanitized") or []) if isinstance(s, str)][:200],
            "skipped": unknown[:50], "skipped_count": len(unknown)}


def _verify_entry(zf, name, decl, dst=None):
    """流式读一个条目（最多读到声明大小 + 1），sha256 要和清单一致；dst 给了就同时写出去。"""
    h = hashlib.sha256()
    n = 0
    want = decl["size"]
    try:
        with zf.open(name) as src:
            while True:
                b = src.read(min(COPY_BUF, want - n + 1))
                if not b:
                    break
                n += len(b)
                if n > want:
                    raise BackupError("%s 解压出来比清单写的大（疑似解压炸弹）" % name[6:])
                h.update(b)
                if dst is not None:
                    dst.write(b)
    except BackupError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError, zlib.error) as e:
        raise BackupError("%s 读不出来（包损坏）：%s" % (name[6:], str(e)[:80]))
    if n != want or h.hexdigest() != decl["sha256"]:
        raise BackupError("%s 的 sha256 校验失败（包被改过或损坏）" % name[6:])


# ---------------------------------------------------------------- 恢复
def _target(rel):
    """恢复写入的位置：真实路径必须在状态根（chat/ 在 CHAT_DIR）里面，任何一级是符号链接都不行。"""
    root = _chat_dir() if rel.startswith("chat/") else _ext_dir() if rel.startswith("packs_ext/") else _state_root()
    p = abs_path(rel)
    rr = os.path.realpath(root)
    parent = os.path.realpath(os.path.dirname(p))
    if parent != rr and not parent.startswith(rr + os.sep):
        raise BackupError("目标路径不在数据目录里：%s" % rel)
    if os.path.islink(p):
        raise BackupError("目标是符号链接，不覆盖：%s" % rel)
    return p


def _makedirs_safe(d):
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o700, exist_ok=True)


def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def restore(path, cats=None, progress=None, by="user"):
    """把备份包里选中的类别恢复到本机。返回 {restored, pre_backup, skipped, restart, warnings}。"""
    info = inspect(path, verify=True)
    have = [c["id"] for c in info["categories"]]
    want = [c for c in CAT_IDS if c in (cats or have) and c in have]
    if cats:
        bad = [c for c in cats if c not in CAT_IDS]
        if bad:
            raise BackupError("不认识的类别：%s" % ", ".join(bad[:5]))
    if not want:
        raise BackupError("没有可恢复的类别（包里没有你选的内容）")
    with zipfile.ZipFile(path) as zf:   # 备份里扩展包声明的数据路径（扩展包自己的数据和密钥文件）：扩展包还没装到这台机器上也认
        _man = json.loads(zf.read("manifest.json").decode("utf-8"))
        _extra_pack_manifests[:] = _zip_pack_manifests(
            zf, {f["path"]: f for f in _man.get("files") or [] if isinstance(f, dict) and safe_rel(f.get("path"))})
    try:
        regs = registry()
    finally:
        _extra_pack_manifests[:] = []
    ext_before = {}
    if "plugins" in want:
        try:
            from wbcore.plugins import packs_ext as _pext
            ext_before = _pext.code_sig()
        except Exception:
            pass
    reg_by = {c["id"]: c for c in regs}
    need = sum(c["bytes"] for c in info["categories"] if c["id"] in want)
    _check_disk(need * 2, "恢复")
    # 1) 先备份当前状态（全部类别，含密钥；快传只在要恢复快传时带上）
    if progress:
        progress("恢复前先备份当前状态…")
    pre_cats = [c for c in CAT_IDS if c != "files" or "files" in want]
    pre = create(pre_cats, include_secrets=True, include_files="files" in want, trigger="pre-restore")
    # 2) 解到暂存目录（逐个校验 sha256）
    work = _ensure_dir(os.path.join(backups_dir(), ".restore-" + uuid.uuid4().hex[:12]))
    new_root, old_root = _ensure_dir(os.path.join(work, "new")), _ensure_dir(os.path.join(work, "old"))
    staged = {c: [] for c in want}
    warnings = []
    restart = False
    try:
        if progress:
            progress("正在解开备份包…")
        with zipfile.ZipFile(path) as zf:
            man = json.loads(zf.read("manifest.json").decode("utf-8"))
            sanitized = set(s for s in (man.get("sanitized") or []) if isinstance(s, str))
            for f in man["files"]:
                rel = safe_rel(f.get("path"))
                cid = classify(rel, regs) if rel else None
                if cid not in staged:
                    continue
                dst = os.path.join(new_root, *rel.split("/"))
                _makedirs_safe(os.path.dirname(dst))
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fo:
                    _verify_entry(zf, "files/" + rel, f, fo)
                staged[cid].append(rel)
        plugin_roots = (os.path.join(new_root, "plugins"), None)
        _extra_plugin_roots[:] = [plugin_roots[0]]
        # 3) 停掉用户插件（要恢复插件时），换完再按新的启用状态加载
        if "plugins" in want:
            _unload_plugins()
        # 4) 逐类替换：拿排他锁 → 当前文件移到 old → 新文件移进来；失败按日志倒序撤销
        done = []
        for cid in want:
            if progress:
                progress("正在恢复：%s" % reg_by[cid]["label"])
            journal = []
            with _Locks(reg_by[cid].get("locks"), exclusive=True):
                try:
                    cur = current_files([cid], regs)[cid]
                    if cid == "plugins" and not any(r.startswith("packs_ext/") for r in staged[cid]):
                        # 备份里没有扩展包（扩展包出现之前的旧备份）：本机装好的扩展包原样留着，不当成「备份里没有就移走」
                        cur = [r for r in cur if not r.startswith("packs_ext/")]
                    olds = {}
                    for rel in cur:
                        src = _target(rel)
                        dst = os.path.join(old_root, *rel.split("/"))
                        _makedirs_safe(os.path.dirname(dst))
                        os.rename(src, dst)
                        journal.append((dst, src))
                        olds[rel] = dst
                    for rel in staged[cid]:
                        src = os.path.join(new_root, *rel.split("/"))
                        kind = field_secret_kind(rel)
                        if kind and ("secrets" not in want or rel in sanitized):
                            _keep_current_secrets(kind, src, olds.get(rel), plugin_roots)
                        dst = _target(rel)
                        _makedirs_safe(os.path.dirname(dst))
                        os.rename(src, dst)
                        journal.append((dst, src))
                        try:
                            os.chmod(dst, 0o600)
                        except OSError:
                            pass
                    for d in set(os.path.dirname(_target(r)) for r in staged[cid]):
                        _fsync_dir(d)
                except BaseException as e:
                    for a, b in reversed(journal):
                        try:
                            _makedirs_safe(os.path.dirname(b))
                            os.rename(a, b)
                        except OSError as ex:
                            print("[backup] 撤销 %s 失败：%r" % (b, ex), flush=True)
                    if isinstance(e, BackupError):
                        raise BackupError("恢复「%s」失败，这一类已撤销：%s。已恢复的类别：%s" % (
                            reg_by[cid]["label"], e, "、".join(reg_by[c]["label"] for c in done) or "无"), 500)
                    raise BackupError("恢复「%s」失败，这一类已撤销：%s。已恢复的类别：%s" % (
                        reg_by[cid]["label"], str(e)[:120], "、".join(reg_by[c]["label"] for c in done) or "无"), 500)
            done.append(cid)
    finally:
        _extra_plugin_roots[:] = []
        try:
            if "plugins" in want:
                restart = not _reload_plugins() or restart
        except Exception as e:
            print("[backup] 插件重载出错：%r" % (e,), flush=True)
            restart = True
        if "plugins" in want:   # 扩展包代码（packs_ext/）：没加载过的当场加载，加载过且变了的要重启（2026-12-04）
            try:
                from wbcore.plugins import packs_ext as _pext
                need, note = _pext.after_restore(ext_before)
                if need:
                    restart = True
                    warnings.append(note)
            except Exception as e:
                print("[backup] 扩展包重载出错：%r" % (e,), flush=True)
                restart = True
                warnings.append("扩展包需要重启服务后才生效")
        shutil.rmtree(work, ignore_errors=True)
    # 5) 让各模块的内存缓存失效
    for cid in want:
        try:
            if not _reload(cid):
                restart = True
        except Exception as e:
            print("[backup] %s 重载出错：%r" % (cid, e), flush=True)
            warnings.append("%s 需要重启服务后才完全生效" % reg_by[cid]["label"])
            restart = True
    _size_cache["data"] = None
    _update_state(last_restore={"at": int(time.time()), "cats": want, "pre_backup": pre["name"], "by": by})
    from wbcore import changes as _changes   # 恢复了一批数据：所有开着的页面全量重读（2026-12-02）
    _changes.bump("all")
    return {"restored": want, "labels": [reg_by[c]["label"] for c in want], "pre_backup": pre["name"],
            "skipped": info["skipped"], "restart": restart, "warnings": warnings}


def _keep_current_secrets(kind, new_path, old_path, plugin_roots):
    """新文件去掉密钥字段，再填回当前文件（old_path，已移到暂存）里的密钥字段；当前没有就不填。"""
    try:
        with open(new_path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    keys = _plugin_secret_keys(kind[7:], plugin_roots) if kind.startswith("plugin:") else ()
    k = "music" if kind == "music" else "plugin"
    data, _ = _strip_secrets(k, data, keys)
    cur = {}
    if old_path:
        try:
            with open(old_path, encoding="utf-8") as f:
                cur = _secret_fields(k, json.load(f), keys)
        except (OSError, ValueError):
            cur = {}
    data = _merge_secrets(k, data, cur)
    with open(new_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- 恢复后让缓存失效
def _unload_plugins():
    from wbcore.plugins import host
    with host._lock:
        for pid, e in list(host._REG.items()):
            if e.get("status") == "on":
                host._unregister_interop(pid)
                e.update({"module": None, "status": "off"})


def _reload_plugins():
    """按恢复后的 plugins_state.json 重新扫描并加载用户插件；内置包启用状态缓存清掉。返回 True = 不用重启。"""
    from wbcore.plugins import host
    from wbcore.plugins import packs as ext
    ext._enabled_cache["map"] = None
    _plugin_decl_cache.clear()
    ok = True
    with host._lock:
        for pid, e in list(host._REG.items()):     # 恢复前文件夹不见了的：清掉旧登记，否则 scan 会沿用「missing」
            if e.get("status") == "missing":
                host._REG.pop(pid, None)
        host.scan()
        if host._started:
            st = host._state()
            for pid in list(st["enabled"]):
                e = host._REG.get(pid)
                if e and e.get("status") not in ("on", "missing"):
                    good, msg = host._activate(pid)
                    if not good:
                        print("[backup] 恢复后插件 %s 没加载：%s" % (pid, msg), flush=True)
    return ok


def _reload_instance():
    from wbcore import config
    with config._inst_lock:
        try:
            with open(config.INSTANCE_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict) or config._instance_shape_errors(raw):
                return False
        except FileNotFoundError:
            return True
        except Exception:
            return False
        new = dict(config._clean_instance(config.GENERIC_INSTANCE), **config._clean_instance(raw))
        keys = set(new) | set(config.INSTANCE)
        config.INSTANCE.clear()
        config.INSTANCE.update(new)
        config.QUICK_LINKS[:] = list(config.INSTANCE.get("quick_links", []))
        config.SERVICES[:] = list(config.INSTANCE.get("services", []))
        config.DISKS[:] = list(config.INSTANCE.get("disks") or config.DEFAULT_DISKS)
    for fn in list(config._on_change):
        try:
            fn(keys)
        except Exception as e:
            print("[backup] 配置联动出错：%r" % e, flush=True)
    return True


def _reload(cid):
    """恢复某一类之后：让这类的内存缓存失效。返回 False = 建议重启。"""
    with _util._JSON_CACHE_LOCK:
        _util._JSON_CACHE.clear()
    if cid == "mindmap":
        from wbcore import mindmap as mm
        mm._summary_cache.clear()
        mm._migrate_failed["sig"] = None
        try:
            mm.mindmap_list()          # 旧 mindmap.json 会在这里按原有逻辑迁移成 mindmaps/main.json
        except Exception as e:
            print("[backup] 导图恢复后读取出错：%r" % (e,), flush=True)
        return True
    if cid == "agents":
        from wbcore import chat
        lst = chat.agents_load()
        if lst:
            chat.CHAT_AGENTS[:] = lst
        chat.agent_tokens()            # 新名单里没有令牌的补上
        return True
    if cid == "secrets":
        from wbcore import auth
        try:
            with open(auth.AUTH_FILE, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("salt") and d.get("hash"):
                auth.AUTH.clear()
                auth.AUTH.update(d)
        except (OSError, ValueError):
            return False
        from wbcore import chat
        chat.agent_tokens()
        return True
    if cid == "settings":
        from wbcore.plugins import packs as ext
        ext._enabled_cache["map"] = None
        return _reload_instance()
    if cid == "notes":
        try:
            from packs.notes import core as nc
            nc._cache.clear()
        except Exception:
            pass
        return True
    if cid == "plugins":
        return True
    return True


# ---------------------------------------------------------------- 后台任务
def job():
    with _job_lock:
        return dict(_job)


def _set_job(**kw):
    with _job_lock:
        _job.update(kw)


def start_job(kind, fn, label=""):
    """后台跑一件事（备份 / 校验 / 恢复）；同一时间只一件。返回 job dict；忙时抛 409。"""
    if not _lock.acquire(False):
        raise BackupError("正在%s，等它做完再试" % (job().get("label") or "处理备份"), 409)
    jid = uuid.uuid4().hex[:16]
    with _job_lock:
        _job.clear()
        _job.update({"id": jid, "kind": kind, "label": label, "state": "running", "msg": label + "…",
                     "started": int(time.time())})

    def run():
        try:
            res = fn(lambda m: _set_job(msg=m))
            _set_job(state="done", result=res, msg="完成", ended=int(time.time()))
        except BackupError as e:
            _set_job(state="error", msg=str(e), code=e.code, ended=int(time.time()))
        except Exception as e:
            print("[backup] %s 出错：%r" % (kind, e), flush=True)
            _set_job(state="error", msg="%s出错：%s" % (label, str(e)[:160]), code=500, ended=int(time.time()))
        finally:
            _lock.release()
    threading.Thread(target=run, daemon=True, name="backup-" + kind).start()
    return job()


def run_sync(fn):
    """不开线程直接做（定时任务、测试用）；同样受「同一时间只一件」约束。"""
    if not _lock.acquire(timeout=600):
        raise BackupError("正在处理别的备份任务", 409)
    try:
        return fn(None)
    finally:
        _lock.release()


# ---------------------------------------------------------------- 定时自动备份
def _slot(now_ts, a):
    """最近一个不晚于 now 的计划时刻（本机时区）。"""
    hh, mm = [int(x) for x in a["time"].split(":")]
    lt = time.localtime(now_ts)
    base = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))
    if a["freq"] == "daily":
        return base if base <= now_ts else base - 86400
    back = (lt.tm_wday - a["weekday"]) % 7
    s = base - back * 86400
    if s > now_ts:
        s -= 7 * 86400
    return s


def _slot_fix(s, a):
    """跨夏令时的日子 mktime 减 86400 会偏一小时：重新对齐到那天的 HH:MM。"""
    hh, mm = [int(x) for x in a["time"].split(":")]
    lt = time.localtime(s)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hh, mm, 0, 0, 0, -1))


def due_slot(now_ts=None):
    """该跑的那一次（只认最近一个错过的时刻，错过多次也只补一次）；没有返回 None。"""
    now_ts = now_ts or time.time()
    s = settings()
    a = s["auto"]
    if not a["enabled"]:
        return None
    slot = _slot_fix(_slot(now_ts, a), a)
    if slot > now_ts:
        slot = _slot_fix(slot - (86400 if a["freq"] == "daily" else 7 * 86400), a)
    st = _load_state()
    done = st.get("last_slot") or 0
    armed = max(s["armed_at"], st.get("armed_at") or 0)
    if not armed:
        _update_state(armed_at=int(now_ts))     # 第一次见到计划：之前的时刻不算错过（不在部署后立刻补跑）
        return None
    if slot <= done or slot < armed:
        return None
    return int(slot)


def auto_categories(a=None):
    """自动备份实际会备的类别 id（按登记顺序）。
    没有 categories：旧行为 = default 类 + include_files 时快传 + include_secrets 时密钥。
    有 categories：所选的（已登记的）+ 保存之后新登记、不在 known 快照里的 default 类。"""
    if a is None:
        a = settings()["auto"]
    regs = registry()
    ids = [c["id"] for c in regs]
    if "categories" not in a:
        want = set(c["id"] for c in regs if c.get("default", True))
        if a.get("include_files"):
            want.add("files")
        if a.get("include_secrets"):
            want.add("secrets")
    else:
        known = set(a.get("known") or [])
        want = set(a["categories"]) | set(c["id"] for c in regs if c.get("default", True) and c["id"] not in known)
    return [c for c in ids if c in want]


def tick(now_ts=None):
    """检查一次是否到点（含重启后补跑错过的那一次）。返回本次生成的备份名或 None。"""
    slot = due_slot(now_ts)
    if slot is None:
        return None
    a = settings()["auto"]
    _update_state(last_slot=slot, last_try=int(time.time()))
    try:
        if "categories" in a:
            cats = auto_categories(a)
            if not cats:
                raise BackupError("自动备份没有可备的类别，请在「自动备份 · 设置」里重新勾选")
            res = run_sync(lambda p: create(cats, include_secrets="secrets" in cats, include_files="files" in cats,
                                            trigger="auto"))
        else:   # 旧设置：和以前完全一样
            res = run_sync(lambda p: create(include_secrets=a["include_secrets"], include_files=a["include_files"],
                                            trigger="auto"))
        _update_state(last_ok={"at": int(time.time()), "name": res["name"], "slot": slot}, last_error=None)
        return res["name"]
    except Exception as e:
        msg = str(e)[:300] if isinstance(e, BackupError) else "出错：%s" % str(e)[:200]
        print("[backup] 自动备份失败：%s" % msg, flush=True)
        _update_state(last_error={"at": int(time.time()), "msg": msg, "slot": slot})
        if a.get("push_on_fail"):
            try:
                from wbcore import webpush
                webpush.send("自动备份失败", msg[:120], "/?mode=settings", "wb-backup", "high")
            except Exception as ex:
                print("[backup] 失败通知没发出：%r" % (ex,), flush=True)
        return None


def _loop():
    time.sleep(20)
    while True:
        try:
            tick()
        except Exception as e:
            print("[backup] 定时检查出错：%r" % (e,), flush=True)
        time.sleep(30)


def start():
    if _sched["started"]:
        return
    _sched["started"] = True
    _cleanup_stale()
    threading.Thread(target=_loop, daemon=True, name="backup-sched").start()


def _cleanup_stale():
    """进程重启：上次没做完的 .part / 暂存目录 / 上传片段（超过一天）清掉。"""
    d = backups_dir()
    try:
        names = os.listdir(d)
    except OSError:
        return
    now = time.time()
    for n in names:
        p = os.path.join(d, n)
        try:
            if n.endswith(".zip.part") or n.startswith((".work-", ".restore-")):
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
        except OSError:
            pass
    inc = os.path.join(d, ".incoming")
    try:
        for n in os.listdir(inc):
            p = os.path.join(inc, n)
            if now - os.path.getmtime(p) > 86400:
                os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------- 上传（分块）
def _inc_dir():
    return _ensure_dir(os.path.join(_ensure_dir(backups_dir()), ".incoming"))


def _up_paths(uid):
    return os.path.join(_inc_dir(), uid + ".json"), os.path.join(_inc_dir(), uid + ".zip")


def _up_load(uid):
    if not isinstance(uid, str) or not UID_RE.fullmatch(uid):
        return None
    d = _util._load_json_file(_up_paths(uid)[0], None)
    return d if isinstance(d, dict) else None


def upload_init(name, size):
    try:
        size = int(size)
    except (TypeError, ValueError):
        raise BackupError("文件大小不对")
    if size <= 0:
        raise BackupError("文件是空的")
    limit = settings()["max_mb"] * 1024 * 1024
    if size > limit:
        raise BackupError("文件 %s 超过上限 %s" % (_util.human_size(size), _util.human_size(limit)), 413)
    _check_disk(size * 3, "上传")
    for n in os.listdir(_inc_dir()):          # 同时只留一个进行中的上传
        if n.endswith((".zip", ".json")):
            try:
                os.remove(os.path.join(_inc_dir(), n))
            except OSError:
                pass
    uid = uuid.uuid4().hex
    jp, zp = _up_paths(uid)
    fd = os.open(zp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    _util.atomic_write_json(jp, {"uid": uid, "name": str(name or "")[:120], "size": size, "received": 0,
                                 "at": int(time.time())}, mode=0o600)
    return {"uid": uid, "chunk": CHUNK_SIZE}


def upload_chunk(uid, offset, length, rfile):
    """收一块。返回 (dict, 请求体是否已读完)。"""
    d = _up_load(uid)
    if not d:
        raise BackupError("这次上传不在了，请重新选择文件", 404)
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        raise BackupError("offset 不对")
    if length <= 0 or length > CHUNK_MAX:
        raise BackupError("分块大小不对（1 字节到 %s）" % _util.human_size(CHUNK_MAX))
    lk = _up_locks.setdefault(uid, threading.Lock())
    if not lk.acquire(timeout=30):
        raise BackupError("正在传另一块", 409)
    try:
        jp, zp = _up_paths(uid)
        cur = os.path.getsize(zp)
        if offset != cur:
            return {"ok": False, "msg": "位置不对，从 %d 继续" % cur, "received": cur, "code": 409}, False
        if offset + length > d["size"]:
            raise BackupError("收到的内容比文件大小还多")
        try:
            with open(zp, "r+b") as f:
                f.seek(offset)
                left = length
                while left > 0:
                    b = rfile.read(min(COPY_BUF, left))
                    if not b:
                        raise IOError("连接中断")
                    f.write(b)
                    left -= len(b)
                f.flush()
                os.fsync(f.fileno())
        except Exception as ex:
            with open(zp, "r+b") as f:
                f.truncate(offset)
            return {"ok": False, "msg": "上传中断：%s" % str(ex)[:80], "received": offset, "code": 400}, True
        d["received"] = offset + length
        _util.atomic_write_json(jp, d, mode=0o600)
        return {"ok": True, "received": d["received"], "done": d["received"] >= d["size"]}, True
    finally:
        lk.release()


def upload_file(uid):
    """传完的上传文件路径；没传完 / 不在返回 None。"""
    d = _up_load(uid)
    if not d or d.get("received") != d.get("size"):
        return None
    zp = _up_paths(uid)[1]
    return zp if os.path.isfile(zp) and os.path.getsize(zp) == d["size"] else None


def upload_cancel(uid):
    if not isinstance(uid, str) or not UID_RE.fullmatch(uid):
        raise BackupError("编号不对")
    for p in _up_paths(uid):
        try:
            os.remove(p)
        except FileNotFoundError:
            pass
    _up_locks.pop(uid, None)


# ---------------------------------------------------------------- HTTP
def _cats_public():
    sizes = category_sizes()
    return [{"id": c["id"], "label": c["label"], "desc": c["desc"], "default": c.get("default", True),
             "secret": bool(c.get("secret")), "big": bool(c.get("big")),
             "files": sizes.get(c["id"], {}).get("files", 0), "bytes": sizes.get(c["id"], {}).get("bytes", 0)}
            for c in CATEGORIES]


def overview():
    s = settings()
    st = _load_state()
    nxt = None
    a = s["auto"]
    if a["enabled"]:
        now = time.time()
        sl = _slot_fix(_slot(now, a), a)
        nxt = int(_slot_fix(sl + (86400 if a["freq"] == "daily" else 7 * 86400), a))
    try:
        free = disk_free()
    except OSError:
        free = 0
    return {"ok": True, "categories": _cats_public(), "settings": {"auto": a, "max_mb": s["max_mb"],
                                                                     "auto_categories": auto_categories(a)},
            "state": {"last_ok": st.get("last_ok"), "last_error": st.get("last_error"), "last_restore": st.get("last_restore"),
                      "next": nxt},
            "backups": list_backups(), "job": job(), "dir": "data/backups/",
            "limits": {"max_mb": s["max_mb"], "chunk": CHUNK_SIZE, "disk_free": free, "keep_min": KEEP_MIN, "keep_max": KEEP_MAX}}


def _same_origin(h):
    return _util.same_origin(h.headers)


def handle_get(h, u, q):
    """GET /api/backup/*（已登录）。"""
    try:
        if u.path == "/api/backup/download":
            p = backup_path((q.get("name") or [""])[0])
            if not p:
                h.send_json({"ok": False, "msg": "这个备份不在了"}, 404)
                return
            _send_file(h, p)
            return
        if h.headers.get("X-WB") != "1":
            h.send_json({"ok": False, "msg": "forbidden"}, 403)
            return
        if u.path == "/api/backup/overview":
            h.send_json(overview())
            return
        if u.path == "/api/backup/status":
            h.send_json({"ok": True, "job": job()})
            return
        h.send_json({"ok": False, "msg": "not found"}, 404)
    except BackupError as e:
        h.send_json({"ok": False, "msg": str(e)}, e.code)


def _send_file(h, p):
    size = os.path.getsize(p)
    name = os.path.basename(p)
    h.send_response(200)
    h.send_header("Content-Type", "application/zip")
    h.send_header("Content-Length", str(size))
    h.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
    h.send_header("Cache-Control", "private, no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.end_headers()
    try:
        with open(p, "rb") as f:
            while True:
                b = f.read(COPY_BUF)
                if not b:
                    break
                h.wfile.write(b)
    except (BrokenPipeError, ConnectionResetError):
        h.close_connection = True


def _src_path(src):
    if isinstance(src, dict) and src.get("upload"):
        p = upload_file(src["upload"])
        if not p:
            raise BackupError("上传的文件不在了或还没传完，请重新上传", 404)
        return p
    if isinstance(src, dict) and src.get("name"):
        p = backup_path(src["name"])
        if not p:
            raise BackupError("这个备份不在了", 404)
        return p
    raise BackupError("要指明恢复哪个备份")


def handle_post(h, u, ln):
    """POST /api/backup/*：登录 + X-WB + 同源；请求体由这里读（分块上传流式读）。"""
    if not h.authed():
        h.close_connection = True
        h.send_json({"ok": False, "msg": "unauthorized"}, 401)
        return
    if h.headers.get("X-WB") != "1" or not _same_origin(h):
        h.close_connection = True
        h.send_json({"ok": False, "msg": "forbidden"}, 403)
        return
    from urllib.parse import parse_qs
    q = parse_qs(u.query)
    try:
        if u.path == "/api/backup/upload/chunk":
            out, consumed = upload_chunk((q.get("uid") or [""])[0], (q.get("offset") or [""])[0], ln, h.rfile)
            if not consumed:
                h.close_connection = True
            code = out.pop("code", 200)
            if code == 200 and out.get("done"):
                uid = (q.get("uid") or [""])[0]
                p = upload_file(uid)
                try:
                    out["job"] = start_job("inspect", lambda pr: dict(inspect(p), source={"upload": uid}), "校验备份")
                except BackupError as e:
                    out["msg"] = str(e)
            h.send_json(out, code)
            return
        if ln > 64 * 1024:
            h.close_connection = True
            h.send_json({"ok": False, "msg": "too large"}, 413)
            return
        raw = h.rfile.read(ln) if ln else b""
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            h.send_json({"ok": False, "msg": "bad json"}, 400)
            return
        if not isinstance(payload, dict):
            payload = {}
        p = u.path
        if p == "/api/backup/create":
            cats = payload.get("categories")
            if cats is not None and (not isinstance(cats, list) or not all(isinstance(c, str) for c in cats)):
                raise BackupError("categories 要是类别 id 列表")
            sec, fil = payload.get("include_secrets") is True, payload.get("include_files") is True
            j = start_job("create", lambda pr: create(cats or None, sec, fil, "manual", pr), "生成备份")
            h.send_json({"ok": True, "job": j}, 202)
            return
        if p == "/api/backup/delete":
            delete_backup(payload.get("name"))
            h.send_json({"ok": True, "backups": list_backups()})
            return
        if p == "/api/backup/settings":
            h.send_json({"ok": True, "settings": save_settings(payload)})
            return
        if p == "/api/backup/upload/init":
            h.send_json(dict(upload_init(payload.get("name"), payload.get("size")), ok=True))
            return
        if p == "/api/backup/upload/cancel":
            upload_cancel(payload.get("uid"))
            h.send_json({"ok": True})
            return
        if p == "/api/backup/inspect":
            path = _src_path({"name": payload.get("name")})
            nm = payload.get("name")
            j = start_job("inspect", lambda pr: dict(inspect(path), source={"name": nm}), "校验备份")
            h.send_json({"ok": True, "job": j}, 202)
            return
        if p == "/api/backup/restore":
            if payload.get("confirm") is not True:
                raise BackupError("恢复会覆盖现有数据，要先确认（confirm: true）")
            cats = payload.get("categories")
            if not isinstance(cats, list) or not cats or not all(isinstance(c, str) for c in cats):
                raise BackupError("要选择恢复哪些类别")
            path = _src_path(payload.get("source"))
            src = payload.get("source")

            def work(pr):
                res = restore(path, cats, pr)
                if isinstance(src, dict) and src.get("upload"):
                    try:
                        upload_cancel(src["upload"])
                    except BackupError:
                        pass
                return res
            j = start_job("restore", work, "恢复")
            h.send_json({"ok": True, "job": j}, 202)
            return
        h.send_json({"ok": False, "msg": "not found"}, 404)
    except BackupError as e:
        if u.path == "/api/backup/upload/chunk":
            h.close_connection = True      # 出错时请求体可能没读完
        h.send_json({"ok": False, "msg": str(e)}, e.code)


# ---------------------------------------------------------------- Agent 能力
def _cap_list(args, ctx):
    lim = args.get("limit") or 20
    rows = list_backups()[:lim]
    return {"ok": True, "backups": [{k: r[k] for k in ("name", "size", "created", "trigger", "include_secrets",
                                                     "include_files", "categories")} for r in rows],
            "auto": settings()["auto"], "auto_categories": auto_categories()}


def _cap_create(args, ctx):
    j = start_job("create", lambda pr: create(None, False, args.get("include_files") is True,
                                              "agent" if ctx.agent else "manual", pr), "生成备份")
    return {"ok": True, "started": True, "job": j["id"],
            "msg": "已开始生成备份（不含密钥），完成后在系统设置「备份与恢复」里能看到"}


def _register_caps():
    try:
        _caps.register("backup.list", _cap_list, _caps.CORE, label="备份与恢复",
                       desc="列出工作台的备份历史（名字、时间、大小、包含哪些类别）和自动备份计划；只读",
                       schema={"limit": {"type": "integer", "min": 1, "max": 100, "desc": "最多几条，默认 20"}})
        _caps.register("backup.create", _cap_create, _caps.CORE, mode="write", label="备份与恢复",
                       desc="立即生成一个工作台备份（不含密钥和登录信息），存在服务器上；撤销不了，Agent 调用每次都要用户在弹窗里确认",
                       schema={"include_files": {"type": "boolean", "desc": "是否带上快传文件（可能很大），默认不带"}})
    except ValueError:
        pass


# ---- 跨模块引用（放在文件末尾，避免循环导入）----
from wbcore.config import BASE, state_dir  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
_register_caps()
