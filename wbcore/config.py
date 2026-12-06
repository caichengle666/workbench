"""部署配置：仓库根目录、标题、监听地址、数据源地址、自选/快捷链接/服务/磁盘。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math


BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 仓库根目录（本文件在 wbcore/ 下）
# 默认把运行数据放在仓库根目录；容器可用 WB_STATE_DIR 将其移到独立宿主机挂载目录。
STATE_DIR = os.path.abspath(os.environ.get("WB_STATE_DIR") or BASE)
# 容器以 uid/gid 10001 运行（Dockerfile USER 10001）：已有部署的 state/ 若仍属 root，启动时这里直接报清楚，不静默失败。
STATE_CHOWN_HINT = "chown -R 10001:10001 state/"
_STATE_SUBDIRS = ("chat", "agent-bus", "data", "plugins", "plugins_draft", "cache", "history", "bg_archive")
_STATE_FILES = ("auth.json", "sessions.json", "agent_tokens.json", "workbench.json")   # 只检查已存在的


def state_dir_problems(path=None):
    """检查运行数据目录能不能用。返回 (致命问题, 警告)，都是文字列表。

    致命：目录建不了/不可写、已有的 auth.json 读不了 —— 启动就停，给出 chown 提示。
    警告：已有的子目录或令牌/会话/实例配置文件不可写 —— 照常启动，但在日志里说清楚。"""
    path = os.path.abspath(path or STATE_DIR)
    fatal, warn = [], []
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        return ["无法创建运行数据目录 %s：%s" % (path, e.strerror or e)], warn
    probe = os.path.join(path, ".wb-write-check-%d" % os.getpid())
    try:
        with open(probe, "w") as f:
            f.write("ok")
        os.remove(probe)
    except OSError as e:
        fatal.append("运行数据目录 %s 不可写：%s" % (path, e.strerror or e))
    auth = os.path.join(path, "auth.json")
    if os.path.lexists(auth):
        try:
            with open(auth, "rb") as f:
                f.read(1)
        except OSError as e:
            fatal.append("%s 读不了：%s" % (auth, e.strerror or e))
    for name in _STATE_SUBDIRS:
        sub = os.path.join(path, name)
        if os.path.isdir(sub) and not os.access(sub, os.W_OK | os.X_OK):
            warn.append("子目录 %s 不可写" % sub)
    for name in _STATE_FILES:
        fp = os.path.join(path, name)
        if name != "auth.json" and os.path.lexists(fp) and not os.access(fp, os.R_OK | os.W_OK):
            warn.append("%s 不可读写" % fp)
    return fatal, warn


def state_dir_error_text(problems, path=None, fatal=True):
    path = os.path.abspath(path or STATE_DIR)
    try:
        who = "uid=%d gid=%d" % (os.geteuid(), os.getegid())
    except AttributeError:
        who = "当前用户"
    head = "启动失败：运行数据目录不可用" if fatal else "警告：运行数据目录有部分文件权限不对，相关功能会出错"
    return ("[workbench] %s（进程身份 %s，目录 %s）。\n  - %s\n"
            "容器版以 uid/gid 10001 运行。已有部署第一次升级到这个版本前，要在宿主机 compose 目录执行一次：\n"
            "    %s\n"
            "（裸机部署请确认运行服务的用户对该目录有读写权限。）详见 docs/CONTAINER.md。"
            % (head, who, path, "\n  - ".join(problems), STATE_CHOWN_HINT))


_fatal, _warn = state_dir_problems(STATE_DIR)
if _fatal:
    # 不能静默失败：后面会读 auth.json、写会话和令牌，权限不对时要么崩、要么悄悄换成默认口令
    print(state_dir_error_text(_fatal + _warn, STATE_DIR), file=sys.stderr, flush=True)
    raise SystemExit(78)
if _warn:
    print(state_dir_error_text(_warn, STATE_DIR, fatal=False), file=sys.stderr, flush=True)
del _fatal, _warn


def state_dir():
    return os.path.abspath(os.environ.get("WB_STATE_DIR") or BASE)


def state_path(*parts):
    return os.path.join(state_dir(), *parts)


# ---- 实例配置 workbench.json（每套部署一份，不进 Git）----
# 内核不带任何公司/行业内容：标题、快捷入口、要探测的外部服务、天气城市、默认启用哪些内置插件包，都在这里。
# 第一次启动没有这个文件时自动生成：若部署方提供了 packs/legacy_instance.json 且看到其中声明的老部署痕迹，就按样板写，
# 否则写成干净的通用版（开源版不带样板，总是通用版）。之后由用户自己改，内核只读。
INSTANCE_FILE = state_path("workbench.json")
# 老部署识别与迁移样板不写在内核里：放在 packs/legacy_instance.json（marks：看到这些文件之一就算老部署；
# env：这些环境变量有值也算；instance：要写进 workbench.json 的内容）。没有这个文件就只会生成通用版。
# 部署方也可以把样板随自己的扩展包一起装（<状态根>/packs_ext/legacy_instance.json，WB_PACKS_EXT 可改目录）；
# 两处都没有 = 通用版。只在没有 workbench.json 的第一次启动用一次。
def legacy_seed_paths():
    ext = os.environ.get("WB_PACKS_EXT", "").strip()
    return (os.path.join(BASE, "packs", "legacy_instance.json"),
            os.path.join(os.path.abspath(ext) if ext else state_path("packs_ext"), "legacy_instance.json"))


def _legacy_seed():
    for p in legacy_seed_paths():
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        if isinstance(d, dict) and isinstance(d.get("instance"), dict):
            return d
    return None


# ---- 产品名（开源版暂用中性名；以后改名先改这里，其余要改的位置见 RELEASE_NOTES.md「改名清单」）----
PRODUCT_NAME = "工作台"          # 中文名：默认标题、页面里的产品称呼
PRODUCT_NAME_EN = "Workbench"    # 英文名
PRODUCT_SLUG = "workbench"       # 机器名：User-Agent、HTTP Server 头等

GENERIC_INSTANCE = {"title": PRODUCT_NAME, "short_name": PRODUCT_NAME, "packs": [], "quick_links": [], "services": []}


def _is_legacy(seed):
    if not seed:
        return False
    if any(os.environ.get(str(e), "").strip() for e in seed.get("env") or []):
        return True
    return any(os.path.exists(state_path(*str(p).split("/"))) for p in seed.get("marks") or [])


def _clean_instance(d):
    """只收认识的字段、类型不对的丢掉，坏配置不挡启动。"""
    out = {}
    if not isinstance(d, dict):
        return out
    for k in ("title", "short_name"):
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()[:40]
    v = d.get("owner")   # 给 Agent 的身份说明：「你是用户（这里）的 AI 助手」
    if isinstance(v, str):
        out["owner"] = v.strip()[:60]
    if isinstance(d.get("packs"), list):
        out["packs"] = [str(x) for x in d["packs"] if isinstance(x, str)][:50]
    for k, n in (("quick_links", 3), ("services", 2)):
        rows = d.get(k)
        if isinstance(rows, list):
            ok = []
            for r in rows[:50]:
                if isinstance(r, (list, tuple)) and len(r) >= n and all(isinstance(x, str) for x in r[:n]) \
                        and r[1].startswith(("http://", "https://")):
                    ok.append(tuple(x[:300] for x in r[:n]))
            out[k] = ok
    rows = d.get("disks")
    if isinstance(rows, list):
        ok = []
        for r in rows[:20]:
            if isinstance(r, (list, tuple)) and len(r) >= 2 and all(isinstance(x, str) for x in r[:2]) \
                    and r[0].strip() and r[1].startswith("/"):
                ok.append((r[0].strip()[:20], r[1].strip()[:200]))
        out["disks"] = ok
    bh = d.get("brief_hour")
    if isinstance(bh, int) and not isinstance(bh, bool) and 0 <= bh <= 23:
        out["brief_hour"] = bh
    na = d.get("notify_agent")
    if isinstance(na, str) and re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", na):
        out["notify_agent"] = na
    if isinstance(d.get("agent_direct"), bool):   # 「让 Agent 直接动手（能撤销的）」（2026-12-02，wbcore/agent_confirm.py）
        out["agent_direct"] = d["agent_direct"]
    c = d.get("city")
    if isinstance(c, dict) and isinstance(c.get("name"), str):
        try:
            lat, lon = float(c["lat"]), float(c["lon"])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                out["city"] = {"name": c["name"][:20], "lat": lat, "lon": lon}
        except Exception:
            pass
    return out


class InstanceConfigError(RuntimeError):
    """workbench.json 无法安全读取时的显式启动错误；不会自动改名或覆盖原文件。"""


def _instance_shape_errors(raw):
    """检查已知字段，避免把结构错误的配置静默清洗成看似正常的默认值。"""
    if not isinstance(raw, dict):
        return ["根节点必须是 JSON 对象"]
    errors = []
    for k in ("title", "short_name"):
        if k in raw and (not isinstance(raw[k], str) or not raw[k].strip() or len(raw[k]) > 40):
            errors.append("%s 必须是 1–40 字的非空文字" % k)
    if "owner" in raw and not isinstance(raw["owner"], str):
        errors.append("owner 必须是文字")
    if "packs" in raw and (not isinstance(raw["packs"], list) or len(raw["packs"]) > 50 or
                            any(not isinstance(x, str) for x in raw["packs"])):
        errors.append("packs 必须是最多 50 项的文字列表")
    for k, min_cols in (("quick_links", 3), ("services", 2), ("disks", 2)):
        if k not in raw:
            continue
        rows = raw[k]
        max_rows = 20 if k == "disks" else 50
        if not isinstance(rows, list) or len(rows) > max_rows:
            errors.append("%s 必须是最多 %d 项的列表" % (k, max_rows))
            continue
        if len(_clean_instance({k: rows}).get(k, [])) != len(rows):
            errors.append("%s 含有格式错误的条目（每项至少 %d 列）" % (k, min_cols))
    if "brief_hour" in raw and (isinstance(raw["brief_hour"], bool) or not isinstance(raw["brief_hour"], int)
                                or not 0 <= raw["brief_hour"] <= 23):
        errors.append("brief_hour 必须是 0–23 的整数")
    if "notify_agent" in raw and (not isinstance(raw["notify_agent"], str)
                                  or not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", raw["notify_agent"])):
        errors.append("notify_agent 格式不正确")
    if "agent_direct" in raw and not isinstance(raw["agent_direct"], bool):
        errors.append("agent_direct 必须是 true / false")
    if "city" in raw:
        city = raw["city"]
        if not isinstance(city, dict) or "city" not in _clean_instance({"city": city}):
            errors.append("city 必须包含有效的 name、lat、lon")
    return errors


def _load_instance():
    missing = object()
    try:
        with open(INSTANCE_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = missing
    except Exception as e:
        raise InstanceConfigError(
            "%s 读取失败（%s）；原文件已保留。请修复 JSON 后重启，或先备份再恢复有效配置。"
            % (INSTANCE_FILE, str(e)[:180])) from e
    if raw is not missing:
        errors = _instance_shape_errors(raw)
        if errors:
            raise InstanceConfigError(
                "%s 配置无效：%s；原文件已保留。请修复这些字段后重启。"
                % (INSTANCE_FILE, "；".join(errors)))
        if raw.get("_from") == "legacy":
            # 老部署：样板后来新增的键（如 owner），文件里没有就按样板补上（只在内存里，不改文件），保证升级后行为不变
            seed = (_legacy_seed() or {}).get("instance") or {}
            raw = dict({k: v for k, v in seed.items() if k not in raw}, **raw)
        got = _clean_instance(raw)
        return dict(_clean_instance(GENERIC_INSTANCE), **got), True
    legacy = _legacy_seed()
    seed = dict(legacy["instance"], _from="legacy") if _is_legacy(legacy) else dict(GENERIC_INSTANCE, _from="generic")
    try:
        tmp = INSTANCE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(seed, f, ensure_ascii=False, indent=1)
        os.replace(tmp, INSTANCE_FILE)
    except Exception:
        pass
    return _clean_instance(seed), False


INSTANCE, _INSTANCE_EXISTED = _load_instance()
APP_TITLE = INSTANCE.get("title", PRODUCT_NAME)
APP_SHORT = INSTANCE.get("short_name", APP_TITLE)
LISTEN_HOST = os.environ.get("WB_HOST", "127.0.0.1")  # 只监听本机；远程访问请套隧道/反代


_SECRET_CACHE = {}   # 路径 -> ((mtime_ns, size, inode), 值)；文件一变就重读


def _read_secret(fname, env):
    v = os.environ.get(env, "").strip()
    if v:
        return v
    path = state_path(fname)
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = _SECRET_CACHE.get(path)
        if hit and hit[0] == sig:
            return hit[1]
        with open(path, encoding="utf-8") as f:
            v = f.read().strip()
        _SECRET_CACHE[path] = (sig, v)
        return v
    except Exception:
        _SECRET_CACHE.pop(path, None)
        return ""


# 快捷入口：(名称, 地址, 说明)；系统状态里额外探测的线上服务：(名称, 地址)（插件包会再加自己的）
# 这几个列表在页面「系统设置」里改了会原地更新（别处 import 的是同一个列表对象，不用重启）
QUICK_LINKS = list(INSTANCE.get("quick_links", []))
SERVICES = list(INSTANCE.get("services", []))
DEFAULT_DISKS = [("系统盘", "/")]
DISKS = list(INSTANCE.get("disks") or DEFAULT_DISKS)   # 系统状态里看的磁盘：(名字, 挂载点)


# ---- 页面「系统设置」改实例配置 ----
_inst_lock = threading.RLock()
_on_change = []   # 配置变了要跟着动的地方（天气换城市等），fn(changed_keys)


def on_instance_change(fn):
    _on_change.append(fn)
    return fn


def app_title():
    return INSTANCE.get("title") or "工作台"


def app_short():
    return INSTANCE.get("short_name") or app_title()


def owner():
    return INSTANCE.get("owner") or ""


def agent_direct():
    """系统设置「让 Agent 直接动手（能撤销的）」（2026-12-02）：没设过 = 开（默认打开）。见 wbcore/agent_confirm.py。"""
    v = INSTANCE.get("agent_direct")
    return v if isinstance(v, bool) else True


def brief_hour():
    """每早简报几点发（用户设备时区，2026-12-06 前是北京时间）：环境变量 WB_BRIEF_HOUR 优先，其次页面设置，默认 8 点。"""
    v = os.environ.get("WB_BRIEF_HOUR", "").strip()
    if v.isdigit() and 0 <= int(v) <= 23:
        return int(v)
    return int(INSTANCE.get("brief_hour", 8))


def notify_agent():
    """提醒和简报发到哪个 Agent 的聊天：环境变量 WB_NOTIFY_AGENT 优先，其次页面设置，默认 muse。"""
    env_value = os.environ.get("WB_NOTIFY_AGENT", "").strip()
    configured = INSTANCE.get("notify_agent") or "muse"
    try:
        from wbcore.chat import CHAT_AGENTS
        valid = [a[0] for a in CHAT_AGENTS]
        if env_value in valid:
            return env_value
        if configured in valid:
            return configured
        return valid[0] if valid else (env_value or configured)
    except Exception:
        return env_value or configured


def instance_update(changes):
    """只改给到的键，workbench.json 里其他键（含不认识的）原样保留；先校验、再原子写盘、再更新内存。
    值不合格（被清洗掉）时抛 ValueError，不写盘。"""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("没有要改的内容")
    with _inst_lock:
        try:
            with open(INSTANCE_FILE, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError
        except FileNotFoundError:
            raw = dict(INSTANCE)
        except Exception:
            raise ValueError("workbench.json 格式坏了，先修好它再在页面上改")
        raw = dict(raw)
        raw.update(changes)
        cleaned = _clean_instance(raw)
        for k, v in changes.items():
            if k not in cleaned and v not in (None, [], ""):
                raise ValueError("「%s」的值不合格" % k)
        for k in [k for k, v in changes.items() if v is None]:
            raw.pop(k, None)
        for k in ("quick_links", "services", "disks"):
            if k in changes:
                raw[k] = [list(x) for x in cleaned.get(k, [])]
        tmp = INSTANCE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=1)
        os.replace(tmp, INSTANCE_FILE)
        new = dict(_clean_instance(GENERIC_INSTANCE), **_clean_instance(raw))
        INSTANCE.clear()
        INSTANCE.update(new)
        QUICK_LINKS[:] = list(INSTANCE.get("quick_links", []))
        SERVICES[:] = list(INSTANCE.get("services", []))
        DISKS[:] = list(INSTANCE.get("disks") or DEFAULT_DISKS)
    for fn in list(_on_change):
        try:
            fn(set(changes))
        except Exception as e:
            print("[workbench] 配置联动出错：%r" % e, flush=True)
    return dict(INSTANCE)

# ---- 提醒与每早简报（内核通用：插件包往里加内容）----
NOTIFY_FILE = state_path("notify.json")
BRIEF_HOUR = brief_hour()        # 兼容旧名（启动时的值）；运行中请用 brief_hour()，页面改了立即生效
NOTIFY_AGENT = notify_agent()    # 兼容旧名；运行中请用 notify_agent()
NOTIFY_SENDER = "工作台"                                      # 不算 Agent 回复，也不会触发 Agent

UA = "Mozilla/5.0 (%s)" % PRODUCT_SLUG
CACHE_DIR = state_path("cache")
os.makedirs(CACHE_DIR, exist_ok=True)
