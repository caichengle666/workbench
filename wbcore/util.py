"""通用小工具：HTML 转义、用户设备时区 / 北京时间、JSON 文件读写。

从 app.py 拆出的内核模块。
"""
import fcntl
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math, copy
from datetime import date, datetime, timedelta, timezone


def esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")



# 图标版本号：按 static 下 6 个图标文件的内容自动算（启动时一次），换图后版本自动变，页面里的图标链接跟着变，
# 浏览器 / PWA 不会再拿一天缓存里的旧图；读文件失败退回固定值（2026-12-07）。
_ICON_FILES = ("logo.svg", "favicon.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "icon-maskable-512.png")


def icon_version():
    h = hashlib.sha1()
    d = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
    try:
        for n in _ICON_FILES:
            with open(os.path.join(d, n), "rb") as f:
                h.update(n.encode() + b"\0" + f.read())
        return h.hexdigest()[:10]
    except Exception:
        return "20261207logo"


ICON_V = icon_version()

def esc_attr(s):
    """放进双引号/单引号属性值里用（esc 不转引号，老代码保持不变）。"""
    return esc(s).replace('"', "&quot;").replace("'", "&#39;")


def seg_tabs(items, cur, label):
    """页面顶部的分段切换（全站统一的子导航，侧栏只放一级入口）。

    items = [(key, href, 文字, 提示点 or "")]，cur 是当前 key，label 给读屏用。
    窄屏横向可滑；提示点非空时在该项右上角亮红点，文字作为悬停提示。
    内核页面和 packs/ 都用它：from wbcore.util import seg_tabs。
    """
    out = []
    for it in items or ():
        try:
            k, href, text, dot = (tuple(it) + ("", "", "", ""))[:4]
        except Exception:
            continue
        if not text:
            continue
        on = k == cur
        out.append('<a href="' + esc_attr(href or "#") + '"' + (' class="on" aria-current="page"' if on else '') + '>' + esc(text)
                   + (('<i class="rd" title="' + esc_attr(dot) + '"></i>') if dot else '') + '</a>')
    if not out:
        return ""
    return '<nav class="seg-tabs" aria-label="' + esc_attr(label) + '">' + "".join(out) + '</nav>'


def bj_now():
    """固定北京时间（UTC+8）的 naive datetime。保留给旧调用和插件；内核「今天 / 现在」改用 user_now() / user_today()（2026-12-06）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=8)


def bj_today():
    """固定北京时间的今天 "YYYY-MM-DD"。保留兼容；内核改用 user_today()。"""
    return bj_now().date().isoformat()


# ---- 用户设备时区（2026-12-06）----
# 用户原话：「不要固定 直接读取用户手机pc 的系统时间 这样最准确」。
# 浏览器把设备时区（IANA 名 + 当前偏移分钟）报给 POST /api/device-tz，存 data/device_tz.json（原子写，0600）；
# 服务端自己要算「今天 / 现在」的地方（首页首屏、待办到点提醒、日程通知、简报、Agent 的 today…）都走 user_now() / user_today()。
# 解析顺序：IANA 名（zoneinfo，带夏令时）→ 上报时的分钟偏移（固定偏移）→ 默认时区 default_tz_name()
# （部署时的 TZ 环境变量，compose.yaml / .env 的 TZ，须是 zoneinfo 认得的 IANA 名；没设或认不得 = Asia/Shanghai，UTC+8）。
# 多台设备时区不同时，以最近一次上报（时区有变化才写）为准；前端界面上的「今天」本来就各自用浏览器本地时间。
DEFAULT_TZ_NAME = "Asia/Shanghai"      # 最后的退回（TZ 环境变量没设 / 认不得时）
DEFAULT_TZ_OFFSET = 480                 # 分钟，东为正（= -Date.getTimezoneOffset()）；DEFAULT_TZ_NAME 缺 tzdata 时用
TZ_OFFSET_MIN, TZ_OFFSET_MAX = -840, 840   # -14h ~ +14h（UTC-12 ~ UTC+14 都在内）
_TZ_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]{0,40}(?:/[A-Za-z0-9_+\-]{1,40}){0,2}")
_TZ_CACHE = {"key": None, "rec": None}
_TZ_LOCK = threading.Lock()
_ZONE_CACHE = {}


def _utcnow():
    """现在（带 UTC 时区）。user_* 都从这里取，测试可以替换它来模拟「北京凌晨 / 白天」。"""
    return datetime.now(timezone.utc)


def device_tz_file():
    from wbcore.config import state_path
    return state_path("data", "device_tz.json")


def clean_tz_name(name):
    """IANA 时区名的形状检查（不查是否真的存在）：合格返回原串，否则 ""。"""
    name = str(name or "").strip() if isinstance(name, str) else ""
    if not name or len(name) > 64 or ".." in name or not _TZ_NAME_RE.fullmatch(name):
        return ""
    return name


def clean_tz_offset(off):
    """分钟偏移（东为正）：整数且在 -840..840 之间返回 int，否则 None（布尔、小数、字符串都不要）。"""
    if isinstance(off, bool) or not isinstance(off, int):
        if isinstance(off, float) and off.is_integer():
            off = int(off)
        else:
            return None
    return off if TZ_OFFSET_MIN <= off <= TZ_OFFSET_MAX else None


def zone_for(name):
    """IANA 名 → tzinfo；zoneinfo 不在 / 缺 tzdata / 名字不认识 → None。结果缓存。"""
    name = clean_tz_name(name)
    if not name:
        return None
    if name in _ZONE_CACHE:
        return _ZONE_CACHE[name]
    z = None
    try:
        from zoneinfo import ZoneInfo
        z = ZoneInfo(name)
        datetime.now(z).utcoffset()   # 有的环境构造成功、用时才报错
    except Exception:
        z = None
    if len(_ZONE_CACHE) < 256:
        _ZONE_CACHE[name] = z
    return z


def default_tz_name():
    """没上报设备时区时用的默认时区名：TZ 环境变量（部署方在 compose.yaml / .env 里配的，如 "Europe/Berlin"，
    前导 ":" 去掉）能被 zoneinfo 解析就用它；没设、是 POSIX 串（"CST-8"）或认不得 → Asia/Shanghai。"""
    name = clean_tz_name(str(os.environ.get("TZ") or "").strip().lstrip(":"))
    if name and zone_for(name) is not None:
        return name
    return DEFAULT_TZ_NAME


def _fixed_tz(minutes):
    return timezone(timedelta(minutes=minutes))


def device_tz_load():
    """最近上报的设备时区记录 {tz, offset, at} 或 None（没有文件 / 坏文件 / 字段不对）。按文件 mtime 缓存。"""
    path = device_tz_file()
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    with _TZ_LOCK:
        if _TZ_CACHE["key"] == key:
            return _TZ_CACHE["rec"]
    rec = None
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            tz, off = clean_tz_name(d.get("tz")), clean_tz_offset(d.get("offset"))
            if tz or off is not None:
                rec = {"tz": tz, "offset": off, "at": d.get("at") if isinstance(d.get("at"), (int, float)) else 0}
    except Exception:
        rec = None
    with _TZ_LOCK:
        _TZ_CACHE["key"], _TZ_CACHE["rec"] = key, rec
    return rec


def device_tz_save(tz, offset):
    """保存一次上报。tz 可空（取不到 IANA 名的浏览器），offset 必须合格。
    返回 (changed, rec)；不合格抛 ValueError（中文原因）。和上次一样不写盘。"""
    name = clean_tz_name(tz) if tz not in (None, "") else ""
    if tz not in (None, "") and not name:
        raise ValueError("时区名格式不对")
    off = clean_tz_offset(offset)
    if off is None:
        raise ValueError("时区偏移要是 -840 到 840 之间的整数（分钟）")
    rec = {"tz": name, "offset": off}
    old = device_tz_load()
    if old and old.get("tz") == name and old.get("offset") == off:
        return False, old
    rec["at"] = int(time.time())
    os.makedirs(os.path.dirname(device_tz_file()), exist_ok=True)
    atomic_write_json(device_tz_file(), rec, mode=0o600)
    with _TZ_LOCK:
        _TZ_CACHE["key"] = None
    return True, rec


# UTC 防护（2026-12-06）：Firefox 防指纹（privacy.resistFingerprinting）/ Tor 浏览器故意把时区报成 UTC，
# 这种上报不能把已存的真实时区（非 UTC）覆盖掉；没存过时照常保存。
_UTC_LIKE_NAMES = frozenset(n.lower() for n in (
    "UTC", "UCT", "GMT", "GMT0", "GMT+0", "GMT-0", "Greenwich", "Universal", "Zulu",
    "Etc/UTC", "Etc/UCT", "Etc/GMT", "Etc/GMT0", "Etc/GMT+0", "Etc/GMT-0", "Etc/Greenwich", "Etc/Universal", "Etc/Zulu"))


def is_utc_like(tz, offset):
    """UTC 类上报：名字是 UTC / Etc/UTC / Etc/GMT / GMT / Etc/UCT / Universal / Zulu 这类（不分大小写），
    或者没名字、只有偏移且偏移为 0。Europe/London 这种真实地区名（冬天也是 0）不算。"""
    name = str(tz or "").strip() if isinstance(tz, str) else ""
    if name:
        return name.lower() in _UTC_LIKE_NAMES
    return clean_tz_offset(offset) == 0


def device_tz_report(tz, offset):
    """POST /api/device-tz 用：先按 device_tz_save 的规矩校验（不合格抛 ValueError），
    UTC 类上报且已存的是非 UTC 时区 → 不覆盖，返回 (False, 旧记录, "utc_guard")；否则保存，返回 (changed, rec, "")。"""
    name = clean_tz_name(tz) if tz not in (None, "") else ""
    if tz not in (None, "") and not name:
        raise ValueError("时区名格式不对")
    off = clean_tz_offset(offset)
    if off is None:
        raise ValueError("时区偏移要是 -840 到 840 之间的整数（分钟）")
    if is_utc_like(name, off):
        old = device_tz_load()
        if old and not is_utc_like(old.get("tz"), old.get("offset")):
            return False, old, "utc_guard"
    changed, rec = device_tz_save(name, off)
    return changed, rec, ""


def user_tz_resolve(rec=None):
    """→ (tzinfo, 来源)。来源：zone（IANA 名解析成功）/ offset（名字解析不了，用上报的分钟偏移）/ default（没上报或无效，北京）。"""
    rec = device_tz_load() if rec is None else rec
    if rec:
        z = zone_for(rec.get("tz"))
        if z is not None:
            return z, "zone"
        off = clean_tz_offset(rec.get("offset"))
        if off is not None:
            return _fixed_tz(off), "offset"
    z = zone_for(default_tz_name())
    return (z if z is not None else _fixed_tz(DEFAULT_TZ_OFFSET)), "default"


def user_tzinfo():
    """用户设备时区的 tzinfo（没上报 = default_tz_name()，默认 Asia/Shanghai；缺 tzdata 时是固定 UTC+8）。"""
    return user_tz_resolve()[0]


def user_now():
    """用户设备时区的「现在」，naive datetime（和 bj_now() 一样不带 tzinfo，可直接替换）。"""
    return _utcnow().astimezone(user_tzinfo()).replace(tzinfo=None)


def user_today():
    """用户设备时区的今天 "YYYY-MM-DD"。"""
    return user_now().date().isoformat()


def user_date():
    """用户设备时区的今天（date 对象）。"""
    return user_now().date()


def user_ts(naive):
    """用户设备时区里的 naive 墙上时间 → Unix 时间戳。"""
    return naive.replace(tzinfo=user_tzinfo()).timestamp()


def user_offset_minutes(at=None):
    """用户时区此刻（或 at 这个 UTC 时刻）的偏移分钟，东为正。"""
    at = at or _utcnow()
    off = at.astimezone(user_tzinfo()).utcoffset()
    return int(off.total_seconds() // 60) if off is not None else DEFAULT_TZ_OFFSET


def user_tz_label():
    """给人看 / 给 Agent 看的时区说明：「America/Phoenix」或「UTC-07:00」；没上报时 default_tz_name()（默认「Asia/Shanghai」）。"""
    rec = device_tz_load()
    tz, src = user_tz_resolve(rec)
    if src == "zone":
        return rec["tz"]
    if src == "default":
        return default_tz_name()
    m = user_offset_minutes()
    return "UTC%s%02d:%02d" % ("+" if m >= 0 else "-", abs(m) // 60, abs(m) % 60)


def user_tz_display():
    """消息正文里的时区说明：Asia/Shanghai（含没上报）写「北京时间」，其余写 user_tz_label()（如「America/Phoenix」「UTC-05:00」）。"""
    label = user_tz_label()
    return "北京时间" if label == DEFAULT_TZ_NAME else label


def user_tz_env():
    """给子进程的 TZ 环境变量（用户插件子进程，2026-12-06）：解析成功的 IANA 名原样；只有偏移时写 POSIX「<+1400>-14:00」；
    没上报 → None（调用方沿用原来的默认）。"""
    rec = device_tz_load()
    tz, src = user_tz_resolve(rec)
    if src == "zone":
        return rec["tz"]
    if src == "offset":
        m = clean_tz_offset(rec.get("offset"))
        sign = "+" if m >= 0 else "-"
        hh, mm = abs(m) // 60, abs(m) % 60
        return "<%s%02d%02d>%s%02d:%02d" % (sign, hh, mm, "-" if m >= 0 else "+", hh, mm)
    return None


def user_tz_state():
    """GET /api/device-tz 与页面 meta 用：{tz（生效的名字或空）, offset（此刻偏移）, source, label, today, reported:{tz, offset, at}|None}。"""
    rec = device_tz_load()
    tz, src = user_tz_resolve(rec)
    name = (rec or {}).get("tz") if src == "zone" else (default_tz_name() if src == "default" else "")
    if src == "default" and zone_for(name) is None:
        name = ""
    now = _utcnow().astimezone(tz)
    off = now.utcoffset()
    return {"tz": name or "", "offset": int(off.total_seconds() // 60) if off is not None else DEFAULT_TZ_OFFSET,
            "source": src, "label": user_tz_label(), "today": now.date().isoformat(),
            "reported": dict(rec) if rec else None}


def when_text(ts, now=None):
    """首页卡片等处的短时间（用户设备时区，2026-12-06 前是北京时间）：刚刚 / N 分钟前 / 今天 14:30 / 昨天 / 11-28 / 2025-11-28。"""
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if ts <= 0:
        return ""
    now = time.time() if now is None else now
    d = now - ts
    if 0 <= d < 90:
        return "刚刚"
    if 0 <= d < 3600:
        return "%d 分钟前" % (d // 60)
    tz = user_tzinfo()   # 2026-12-06 起按用户设备时区（原固定北京）
    t, n = datetime.fromtimestamp(ts, tz), datetime.fromtimestamp(now, tz)
    if t.date() == n.date():
        return "今天 %02d:%02d" % (t.hour, t.minute)
    if (n.date() - t.date()).days == 1:
        return "昨天"
    return "%02d-%02d" % (t.month, t.day) if t.year == n.year else t.strftime("%Y-%m-%d")


def _load_json_file(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _save_json_file(path, data):
    atomic_write_json(path, data, mode=None, fsync=False)


# ---- 共用小工具（2026-11-28 去重：原来各模块各写一份，行为照原样） ----
def atomic_write_json(path, obj, mode=0o600, indent=None, sort_keys=False, separators=None,
                      fsync=True, makedirs=False):
    """把 obj 写成 JSON：同目录临时文件（名字以 .tmp 结尾、每次不同）→ flush/fsync → os.replace。

    mode：新文件权限（0o600 这类私有权限在 replace 后再 chmod 一次）；None = 跟普通 open() 一样按 umask。
    写失败时删掉临时文件再把异常抛出去，目标文件保持原样。
    """
    if makedirs:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = "%s.%d.%d.%s.tmp" % (path, os.getpid(), threading.get_ident(), secrets.token_hex(3))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=indent, sort_keys=sort_keys, separators=separators)
            if fsync:
                f.flush()
                os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if mode is not None and not (mode & 0o077):
        try:
            os.chmod(path, mode)
        except OSError:
            pass


_JSON_CACHE = {}
_JSON_CACHE_LOCK = threading.Lock()


def read_json_cached(path, default=None):
    """读 JSON 文件，按 (mtime_ns, size, inode) 缓存解析结果；文件没变就不重读。

    每次返回一份深拷贝，调用方随便改。读不了/坏文件返回 default（不缓存）。
    """
    try:
        st = os.stat(path)
    except OSError:
        with _JSON_CACHE_LOCK:
            _JSON_CACHE.pop(path, None)
        return default
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    with _JSON_CACHE_LOCK:
        hit = _JSON_CACHE.get(path)
    if hit is None or hit[0] != sig:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return default
        hit = (sig, data)
        with _JSON_CACHE_LOCK:
            _JSON_CACHE[path] = hit
    return copy.deepcopy(hit[1])


def parse_byte_range(h, size):
    """HTTP Range 头 → None（发整个文件；非法/多段按 RFC 忽略）、(start, end) 或 "unsat"（416）。"""
    if not h:
        return None
    h = h.strip()
    if not h.lower().startswith("bytes="):
        return None
    spec = h[6:].strip()
    if "," in spec:
        return None
    m = re.fullmatch(r"([0-9]{0,18})\s*-\s*([0-9]{0,18})", spec)
    if not m:
        return None
    a, b = m.group(1), m.group(2)
    if a == "" and b == "":
        return None
    if a == "":
        n = int(b)
        if n == 0 or size == 0:
            return "unsat"
        return max(0, size - n), size - 1
    start = int(a)
    end = int(b) if b != "" else size - 1
    if b != "" and end < start:
        return None
    if start >= size:
        return "unsat"
    return start, min(end, size - 1)


def human_size(n):
    """字节数 → 「512 B」「3.2 MB」，最大单位 GB。"""
    n = float(n or 0)
    for u in ("B", "KB", "MB"):
        if n < 1024:
            return ("%d %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0
    return "%.1f GB" % n


def append_log(path, line, max_bytes=512 * 1024):
    """往日志文件追加一行；超过 max_bytes 先轮转成 .1。出错静默（日志不能拖垮功能）。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > max_bytes:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


class FileLock(object):
    """跨进程排他文件锁（flock）：with FileLock(路径): ...；锁文件不存在就建（0600，顺便建目录）。"""

    def __init__(self, path):
        self.path = path

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        self.f = os.fdopen(fd, "r+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def backup_bad(path, logger, why, move=False, ignore_missing=False, chmod_fatal=True,
               fail_message="", success_note=""):
    """把损坏文件备份成 .bad-时间-随机；返回备份路径，失败返回 None。

    move=True 时原子移走源文件；否则复制并保留源文件，由调用方决定何时重建。
    fail_message 非空时备份失败抛 OSError，供必须避免覆盖唯一坏数据的调用方使用。
    """
    dst = "%s.bad-%s-%s" % (path, time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(2))
    try:
        if move:
            os.replace(path, dst)
        else:
            shutil.copy2(path, dst)
        if chmod_fatal:
            os.chmod(dst, 0o600)
        else:
            try:
                os.chmod(dst, 0o600)
            except OSError:
                pass
        print("[%s] %s：已备份到 %s%s" % (logger, why, os.path.basename(dst), success_note), flush=True)
        return dst
    except FileNotFoundError as e:
        if ignore_missing:
            return None
        error = e
    except Exception as e:
        error = e
    print("[%s] %s，备份失败：%r" % (logger, why, error), flush=True)
    if fail_message:
        raise OSError("%s：%r" % (fail_message, error))
    return None


class JsonTx(object):
    """持模块进程锁（可选）和文件锁，锁内 load；正常退出时提交，异常退出不保存。

    load/save 由调用方提供，JsonTx 不解释 JSON 形状。on_commit 可替代默认 save，
    save_on_exit=False 可供调用方在锁内显式保存；nochange_key 用于可选跳过提交的哨兵。
    """

    def __init__(self, path, lock_path, load, save, thread_lock=None, nochange_key=None,
                 on_commit=None, save_on_exit=True):
        self.path = path
        self.lock_path = lock_path
        self.load = load
        self.save = save
        self.thread_lock = thread_lock
        self.nochange_key = nochange_key
        self.on_commit = on_commit
        self.save_on_exit = save_on_exit
        self._thread_locked = False
        self._file_locked = False

    def __enter__(self):
        if self.thread_lock is not None:
            self.thread_lock.acquire()
            self._thread_locked = True
        try:
            self.file_lock = FileLock(self.lock_path)
            self.file_lock.__enter__()
            self._file_locked = True
            self.value = self.load()
            return self.value
        except BaseException:
            try:
                if self._file_locked:
                    self.file_lock.__exit__(None, None, None)
            finally:
                if self._thread_locked:
                    self.thread_lock.release()
                    self._thread_locked = False
            raise

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is None and self.save_on_exit:
                save = True
                if self.nochange_key and isinstance(self.value, dict):
                    save = not self.value.pop(self.nochange_key, False)
                if save:
                    if self.on_commit is not None:
                        self.on_commit(self.value)
                    else:
                        self.save(self.value)
        finally:
            try:
                if self._file_locked:
                    self.file_lock.__exit__(exc_type, exc_value, traceback)
                    self._file_locked = False
            finally:
                if self._thread_locked:
                    self.thread_lock.release()
                    self._thread_locked = False
        return False


def same_origin(headers):
    """浏览器 POST 的同源核对（2026-12-02 从邮箱包挪出来共用）：Origin 有就必须和 Host 一致，
    Sec-Fetch-Site 有就必须是 same-origin / none。老浏览器两个头都没有时放行（还有登录 + X-WB 兜着）。"""
    origin = headers.get("Origin", "") or ""
    site = headers.get("Sec-Fetch-Site", "") or ""
    if origin and urllib.parse.urlparse(origin).netloc != (headers.get("Host", "") or ""):
        return False
    return site in ("", "same-origin", "none")


_ADDR_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+\Z")


def parse_addr_list(value, max_n=20):
    """收件人 / 抄送：字符串（逗号、分号、换行分隔，可带名字「张三 <a@b.cn>」）或字符串列表
    -> [(名字, 地址)]，按地址去重（不分大小写）。地址不合格、超过 max_n 个 raise ValueError（人话）。
    名字去掉控制字符和尖括号、≤80 字；地址只认 ASCII（国际化邮箱地址暂不支持）。"""
    from email.utils import parseaddr
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        parts = []
        for v in value:
            if not isinstance(v, str):
                raise ValueError("邮箱地址要是文字")
            parts.append(v)
        value = ", ".join(parts)
    if not isinstance(value, str):
        raise ValueError("邮箱地址格式不对")
    if len(value) > max_n * 340:
        raise ValueError("邮箱地址太长")
    value = re.sub(r"[\r\n;；，]+", ",", value)
    pieces, buf, quote, angle = [], [], False, False   # 按逗号切，引号 / 尖括号里的逗号不算
    for ch in value:
        if ch == '"' and not angle:
            quote = not quote
        elif ch == "<" and not quote:
            angle = True
        elif ch == ">" and not quote:
            angle = False
        if ch == "," and not quote and not angle:
            pieces.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    pieces.append("".join(buf))
    out, seen = [], set()
    for piece in pieces:
        if not piece.strip():
            continue
        name, addr = parseaddr(piece.strip())
        if not addr and "@" not in piece:
            name, addr = "", piece.strip()
        name = re.sub(r"[\x00-\x1f\x7f<>\"]", "", name or "").strip()[:80]
        addr = (addr or "").strip()
        if not addr and not name:
            continue
        if not addr or not _ADDR_RE.match(addr) or len(addr) > 254:
            raise ValueError("邮箱地址不对：%s" % ((addr or name)[:60]))
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append((name, addr))
        if len(out) > max_n:
            raise ValueError("一次最多 %d 个地址" % max_n)
    return out


# ---------------------------------------------------------------- 上传文件名 / 流式读请求体（2026-12-02 从快传挪出来共用：快传、邮箱附件）
_FN_CTRL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_FN_RESERVED = re.compile(r'[<>:"|?*]')
_FN_WIN_DEV = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?", re.I)


def split_ext(name):
    """「报价单.PDF」-> ("报价单", "pdf")；扩展名 1–10 位字母数字，统一小写；没有扩展名返回 (原名, "")。"""
    m = re.fullmatch(r"(.+)\.([A-Za-z0-9]{1,10})", name or "")
    if not m:
        return name or "", ""
    return m.group(1), m.group(2).lower()


def clean_filename(name, max_chars=120, max_bytes=240, default="未命名"):
    """用户给的文件名 -> 安全的文件名（只用于显示 / 下载名 / 邮件附件名，从不拿来拼磁盘路径）：
    防路径穿越（只取最后一段，反斜杠和 / 都算分隔）、NFC 规范化、去控制字符和方向控制符、<>:"|?* 换成 _、
    去首尾点和空格、Windows 设备名前加 _、限 max_chars 字 / max_bytes 字节并保留扩展名。"""
    import unicodedata
    s = unicodedata.normalize("NFC", str(name or ""))
    s = s.replace("\\", "/").split("/")[-1]
    s = _FN_CTRL.sub("", s)
    s = _FN_RESERVED.sub("_", s)
    s = re.sub(r"\s+", " ", s).strip().strip(".").strip()
    if not s or s in (".", ".."):
        s = default
    if _FN_WIN_DEV.fullmatch(s):
        s = "_" + s
    stem, ext_ = split_ext(s)
    tail = ("." + ext_) if ext_ else ""
    room = max_chars - len(tail)
    stem = stem[:max(1, room)]
    while len((stem + tail).encode("utf-8")) > max_bytes and len(stem) > 1:
        stem = stem[:-1]
    return (stem.rstrip() or default) + tail


def read_into(rfile, fobj, length, buf=256 * 1024):
    """从 rfile 读 length 字节写进 fobj（每次最多 buf 字节，不整体进内存）；读不满（断线）抛 IOError。"""
    left = length
    while left > 0:
        b = rfile.read(min(buf, left))
        if not b:
            raise IOError("连接中断，只收到 %d/%d 字节" % (length - left, length))
        fobj.write(b)
        left -= len(b)


def fingerprint(obj):
    """对象内容的指纹（2026-12-02，Agent 操作记录的撤销用）：规范 JSON（键排序、不转义中文）的 sha256 前 16 位。
    只用来比「之后有没有人改过」，不可逆、不含原文；obj 要能 JSON 序列化（别的类型按 str）。"""
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
