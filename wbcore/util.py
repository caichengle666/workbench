"""通用小工具：HTML 转义、北京时间、JSON 文件读写。

从 app.py 拆出的内核模块。
"""
import fcntl
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math, copy
from datetime import date, datetime, timedelta, timezone


def esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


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
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=8)


def bj_today():
    return bj_now().date().isoformat()


def when_text(ts, now=None):
    """首页卡片等处的短时间（北京时间，2026-11-30）：刚刚 / N 分钟前 / 今天 14:30 / 昨天 / 11-28 / 2025-11-28。"""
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
    tz = timezone(timedelta(hours=8))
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
