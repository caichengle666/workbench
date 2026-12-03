"""文件快传：存储、清理、签名链接、文本读取（纯标准库；有 PIL 时顺便做缩略图）。

数据都在 data/files/（运行态，不进仓库）：
  blobs/<id>        文件内容（id 是 32 位十六进制，不带扩展名，文件名只在元数据里）
  meta/<id>.json    每个文件一份元数据（没有总索引：坏一个只影响一个）
  tmp/<uid>.part    分块上传中的内容；tmp/<uid>.json 上传进度（完成后留 1 小时给客户端查结果）
  thumbs/<id>.jpg   缩略图缓存（只在有 PIL 时生成）
  sign.key          下载链接签名密钥（权限 600，不打印、不回传）

一组文件 = 原件 + Agent 写回的各个版本，元数据里 group 相同、v 递增；组里 v 最小的那个就是主文件，
所以删掉原件后最早的版本自动成为主文件。保留期按每个文件自己的上传时间算，「永久保存」也是每个文件单独设。
"""
import codecs
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from urllib.parse import quote

from wbcore import util as _util
from wbcore import changes as _changes

ID_RE = re.compile(r"[0-9a-f]{32}")
CHUNK_MAX = 16 * 1024 * 1024        # 单个分块上限（Cloudflare 免费版单请求 100MB，分块后大文件也能传）
CHUNK_SIZE = 8 * 1024 * 1024        # 建议客户端用的分块大小
COPY_BUF = 256 * 1024
PENDING_MAX = 30                    # 同时进行中的上传最多这么多
TMP_IDLE = 24 * 3600                # 上传中断超过 24 小时的残留在清理时删掉
DONE_KEEP = 3600                    # 上传完成的记录留 1 小时（客户端重试最后一块时能查到结果）
NAME_MAX = 120
SIGN_TTL_DEFAULT = 3600
SIGN_TTL_MAX = 7 * 86400
TEXT_MAX_CHARS = 100000
THUMB_RAW_MAX = 3 * 1024 * 1024     # 没有 PIL 时，这么大以内的图片直接用原图当缩略图

DEFAULTS = {"files_max_mb": 200, "files_keep_days": 7, "files_reserve_mb": 1024,
            "files_clip_keep_days": 7, "files_clip_notify": 1}     # 后两个是剪贴板（packs/files/clip.py）
LIMITS = {"files_max_mb": (1, 4096), "files_keep_days": (1, 3650), "files_reserve_mb": (0, 1024 * 1024),
          "files_clip_keep_days": (0, 365), "files_clip_notify": (0, 1)}

IMAGE_EXT = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
             "bmp": "image/bmp", "avif": "image/avif", "heic": "image/heic", "heif": "image/heif"}
TEXT_EXT = {"txt", "md", "csv", "json", "log"}
AUDIO_EXT = {"mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac", "wav": "audio/wav", "ogg": "audio/ogg",
             "oga": "audio/ogg", "opus": "audio/ogg", "flac": "audio/flac"}
VIDEO_EXT = {"mp4": "video/mp4", "m4v": "video/mp4", "webm": "video/webm", "mov": "video/quicktime", "ogv": "video/ogg"}
DOC_MIME = {"pdf": "application/pdf",
            "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "doc": "application/msword",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "xls": "application/vnd.ms-excel",
            "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            "ppt": "application/vnd.ms-powerpoint", "zip": "application/zip", "rar": "application/vnd.rar",
            "7z": "application/x-7z-compressed", "gz": "application/gzip", "tar": "application/x-tar",
            "txt": "text/plain", "md": "text/markdown", "csv": "text/csv", "json": "application/json", "log": "text/plain"}
# 这些不管叫什么一律按「附件 + application/octet-stream」给，不让浏览器当网页/脚本渲染（防同源 XSS）
DANGEROUS_EXT = {"html", "htm", "xhtml", "xht", "shtml", "svg", "svgz", "xml", "xsl", "xslt", "mht", "mhtml", "js", "mjs",
                 "swf", "hta", "php", "jsp", "asp", "aspx", "rdf", "vtt"}
IMAGE_THUMB_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "avif"}
CSP_ATTACH = "sandbox; default-src 'none'"
CSP_INLINE = "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'"

_lock = threading.RLock()
_upload_locks = {}
ROOT = None   # 测试可以改成临时目录；None = state_path("data", "files")


# ---------------- 目录与设置 ----------------
def root():
    return ROOT or state_path("data", "files")


def _d(*parts):
    return os.path.join(root(), *parts)


def ensure_dirs():
    for sub in ("blobs", "meta", "tmp", "thumbs"):
        os.makedirs(_d(sub), exist_ok=True)
    try:
        os.chmod(root(), 0o700)
    except OSError:
        pass


def setting(name):
    lo, hi = LIMITS[name]
    try:
        v = float(ext.setting(name, DEFAULTS[name]))
    except Exception:
        v = DEFAULTS[name]
    if v != v:   # NaN
        v = DEFAULTS[name]
    return int(max(lo, min(hi, v)))


def max_bytes():
    return setting("files_max_mb") * 1024 * 1024


def keep_days():
    return setting("files_keep_days")


def reserve_bytes():
    return setting("files_reserve_mb") * 1024 * 1024


def disk_free():
    """磁盘剩余字节；测试里 mock 这个函数模拟磁盘不足。"""
    ensure_dirs()
    return shutil.disk_usage(root()).free


human = _util.human_size


def check_disk(need):
    """need 字节写得下（并保留余量）就返回 None，否则返回人话原因。"""
    try:
        free = disk_free()
    except OSError:
        return "读不到磁盘剩余空间，先不上传"
    res = reserve_bytes()
    if free - need < res:
        return "服务器磁盘空间不够：剩余 %s，这个文件还要 %s，并且要保留 %s 余量。请先删掉一些文件。" % (
            human(free), human(need), human(res))
    return None


# ---------------- 文件名 ----------------
def clean_name(name):
    """防路径穿越（只取最后一段）、去控制字符和方向控制符、替换保留字符、限制长度（保留扩展名）。
    2026-12-02 起实现挪到 wbcore/util.clean_filename（邮箱附件共用），规则不变。"""
    return _util.clean_filename(name, NAME_MAX, 240)


def split_ext(name):
    return _util.split_ext(name)


def ext_of(name):
    return split_ext(name)[1]


def _unique_name(name, taken):
    if name.lower() not in taken:
        return name
    stem, e = split_ext(name)
    tail = ("." + e) if e else ""
    for i in range(2, 10000):
        cand = "%s (%d)%s" % (stem, i, tail)
        if cand.lower() not in taken:
            return cand
    return "%s-%s%s" % (stem, uuid.uuid4().hex[:6], tail)


# ---------------- 类型 ----------------
def kind_of(e):
    """预览方式：image / text / pdf / audio / video / none。"""
    if e in DANGEROUS_EXT:
        return "none"
    if e in IMAGE_EXT:
        return "image"
    if e in TEXT_EXT:
        return "text"
    if e == "pdf":
        return "pdf"
    if e in AUDIO_EXT:
        return "audio"
    if e in VIDEO_EXT:
        return "video"
    return "none"


def mime_of(e):
    if e in DANGEROUS_EXT:
        return "application/octet-stream"
    return IMAGE_EXT.get(e) or AUDIO_EXT.get(e) or VIDEO_EXT.get(e) or DOC_MIME.get(e) or "application/octet-stream"


def group_of(e):
    """列表筛选用：image / doc / media / other。"""
    k = kind_of(e)
    if k == "image":
        return "image"
    if k in ("audio", "video"):
        return "media"
    if k in ("text", "pdf") or e in DOC_MIME:
        return "doc"
    return "other"


# ---------------- 元数据 ----------------
def _meta_path(fid):
    return _d("meta", fid + ".json")


def blob_path(fid):
    return _d("blobs", fid)


def _write_json(path, obj):
    _util.atomic_write_json(path, obj)


def get(fid):
    if not isinstance(fid, str) or not ID_RE.fullmatch(fid):
        return None
    try:
        with open(_meta_path(fid), encoding="utf-8") as f:
            m = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict) or m.get("id") != fid or not os.path.isfile(blob_path(fid)):
        return None
    return m


def all_meta():
    ensure_dirs()
    out = []
    for n in os.listdir(_d("meta")):
        if n.endswith(".json") and ID_RE.fullmatch(n[:-5]):
            m = get(n[:-5])
            if m:
                out.append(m)
    return out


def _taken_names():
    return {str(m.get("name") or "").lower() for m in all_meta()}


def expires_at(m):
    if m.get("pinned"):
        return None
    return int(m.get("created") or 0) + keep_days() * 86400


def public(m, now=None):
    """给页面/Agent 看的字段（不含授权记录）。"""
    now = now or time.time()
    e = m.get("ext") or ""
    exp = expires_at(m)
    left = None if exp is None else max(0, int((exp - now + 86399) // 86400))
    return {"id": m["id"], "name": m["name"], "size": m["size"], "mime": mime_of(e), "ext": e, "kind": kind_of(e),
            "group_type": group_of(e), "created": m["created"], "pinned": bool(m.get("pinned")), "expires_at": exp,
            "days_left": left, "group": m["group"], "v": m["v"], "by": m.get("by") or "user",
            "by_name": m.get("by_name") or "", "note": m.get("note") or "",
            "thumb": kind_of(e) == "image" and e in IMAGE_THUMB_EXT}


def groups(q="", kind="", now=None):
    """按组列出：[{主文件字段..., versions: [其余版本]}]，按组里最新的时间倒序。q 按名称搜（组里任何一个文件名命中都算）。"""
    by = {}
    for m in all_meta():
        by.setdefault(m["group"], []).append(m)
    q = (q or "").strip().lower()
    out = []
    for gid, rows in by.items():
        rows.sort(key=lambda m: (m["v"], m["created"]))
        if q and not any(q in str(m["name"]).lower() for m in rows):
            continue
        items = [public(m, now) for m in rows]
        if kind == "pinned" and not any(i["pinned"] for i in items):
            continue
        if kind in ("image", "doc", "media", "other") and not any(i["group_type"] == kind for i in items):
            continue
        head = dict(items[0])
        head["versions"] = items[1:]
        head["latest"] = max(i["created"] for i in items)
        out.append(head)
    out.sort(key=lambda g: (-g["latest"], g["name"]))
    return out


def usage():
    total, n = 0, 0
    for m in all_meta():
        total += int(m.get("size") or 0)
        n += 1
    return {"files": n, "bytes": total}


def _commit(src_path, name, size, by="user", by_name="", note="", group=None, v=1):
    """把写好的临时文件放进 blobs/（原子 rename），写元数据。同名自动加后缀（在锁里选名字，并发上传也不会重名）。"""
    ensure_dirs()
    fid = uuid.uuid4().hex
    e = ext_of(name)
    with _lock:
        name = _unique_name(clean_name(name), _taken_names())
        grants = {}
        if group is not None:
            mates = [m for m in all_meta() if m["group"] == group]
            v = (max([m["v"] for m in mates]) if mates else 0) + 1
            for m in mates:   # 新版本继承整组的「交给过谁」，删掉原件后授权仍在
                for c, t in (m.get("grants") or {}).items():
                    grants[c] = max(grants.get(c, 0), int(t or 0))
        os.replace(src_path, blob_path(fid))
        try:
            os.chmod(blob_path(fid), 0o600)
        except OSError:
            pass
        m = {"id": fid, "name": name, "size": int(size), "ext": ext_of(name) or e, "created": int(time.time()),
             "pinned": False, "group": group or fid, "v": int(v), "by": by, "by_name": by_name, "note": note[:200],
             "grants": grants}
        _write_json(_meta_path(fid), m)
    _changes.bump("file", fid)   # 新文件（上传收完、Agent 写回新版本、从别处存进来）：开着的快传页、首页小卡跟着变（2026-12-02）
    return m


def set_pinned(fid, on):
    with _lock:
        m = get(fid)
        if not m:
            raise LookupError("文件不在了")
        m["pinned"] = bool(on)
        _write_json(_meta_path(fid), m)
    return m


def delete(fid):
    """删除一个文件（立即删盘上内容），返回释放的字节数；不存在返回 None。组里其他版本保留。"""
    with _lock:
        if not isinstance(fid, str) or not ID_RE.fullmatch(fid):
            return None
        m = get(fid)
        size = int(m.get("size") or 0) if m else 0
        found = False
        for p in (blob_path(fid), _meta_path(fid), _d("thumbs", fid + ".jpg")):
            try:
                os.remove(p)
                found = True
            except FileNotFoundError:
                pass
        return size if (m or found) else None


def group_members(fid):
    m = get(fid)
    if not m:
        return []
    return sorted([x for x in all_meta() if x["group"] == m["group"]], key=lambda x: x["v"])


def grant(fid, conv):
    """「交给 Agent」后记下：这个文件（整组）交给过哪个会话，用于核对 Agent 写回版本的权限和通知发到哪。"""
    with _lock:
        for m in group_members(fid):
            g = m.get("grants") if isinstance(m.get("grants"), dict) else {}
            g[conv] = int(time.time())
            m["grants"] = g
            _write_json(_meta_path(m["id"]), m)


def granted_convs(fid):
    out = {}
    for m in group_members(fid):
        for c, t in (m.get("grants") or {}).items():
            out[c] = max(out.get(c, 0), int(t or 0))
    return out


# ---------------- 分块上传 ----------------
def _up_paths(uid):
    return _d("tmp", uid + ".json"), _d("tmp", uid + ".part")


def _up_load(uid):
    if not isinstance(uid, str) or not ID_RE.fullmatch(uid):
        return None
    try:
        with open(_up_paths(uid)[0], encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def upload_init(name, size):
    """开始一个上传。返回 (状态码, dict)。"""
    ensure_dirs()
    if not isinstance(name, str) or not name.strip():
        return 400, {"ok": False, "msg": "缺文件名"}
    try:
        size = int(size)
    except (TypeError, ValueError):
        return 400, {"ok": False, "msg": "文件大小不对"}
    if size <= 0:
        return 400, {"ok": False, "msg": "文件是空的（0 字节），没有上传"}
    if size > max_bytes():
        return 413, {"ok": False, "msg": "文件太大：%s，单个上限 %s（可在设置里改）" % (human(size), human(max_bytes()))}
    why = check_disk(size)
    if why:
        return 507, {"ok": False, "msg": why}
    pending = [n for n in os.listdir(_d("tmp")) if n.endswith(".part")]
    if len(pending) >= PENDING_MAX:
        return 429, {"ok": False, "msg": "同时进行的上传太多了，等前面的传完再试"}
    uid = uuid.uuid4().hex
    jp, pp = _up_paths(uid)
    with open(pp, "wb"):
        pass
    _write_json(jp, {"uid": uid, "name": clean_name(name), "size": size, "received": 0, "at": int(time.time())})
    return 200, {"ok": True, "uid": uid, "chunk": CHUNK_SIZE, "name": clean_name(name)}


def upload_status(uid):
    d = _up_load(uid)
    if not d:
        return 404, {"ok": False, "msg": "这次上传不在了（可能已过期），请重新上传"}
    out = {"ok": True, "uid": uid, "size": d["size"], "received": d.get("received", 0)}
    if d.get("done"):
        m = get(d["done"])
        out["done"] = True
        if m:
            out["item"] = public(m)
    return 200, out


def upload_cancel(uid):
    d = _up_load(uid)
    if not d:
        return 404, {"ok": False, "msg": "这次上传不在了"}
    lk = _upload_locks.setdefault(uid, threading.Lock())
    with lk:
        for p in _up_paths(uid):
            try:
                os.remove(p)
            except FileNotFoundError:
                pass
    _upload_locks.pop(uid, None)
    return 200, {"ok": True}


def read_into(rfile, fobj, length):
    """从 rfile 读 length 字节写进 fobj；读不满（断线）抛 IOError。（实现在 wbcore/util.read_into，2026-12-02 起共用）"""
    _util.read_into(rfile, fobj, length, COPY_BUF)


def upload_chunk(uid, offset, length, rfile):
    """收一块。返回 (状态码, dict, 请求体是否已读完)。断线时把 .part 截回这块之前，下次从 received 续传。"""
    d = _up_load(uid)
    if not d:
        return 404, {"ok": False, "msg": "这次上传不在了（可能已过期），请重新上传"}, False
    if d.get("done"):
        m = get(d["done"])
        return 200, {"ok": True, "done": True, "item": public(m) if m else None}, False
    try:
        offset = int(offset)
    except (TypeError, ValueError):
        return 400, {"ok": False, "msg": "offset 不对"}, False
    if length <= 0 or length > CHUNK_MAX:
        return 400, {"ok": False, "msg": "分块大小不对（1 字节到 %s）" % human(CHUNK_MAX)}, False
    lk = _upload_locks.setdefault(uid, threading.Lock())
    if not lk.acquire(timeout=30):
        return 409, {"ok": False, "msg": "这个文件正在上传另一块", "received": d.get("received", 0)}, False
    try:
        d = _up_load(uid)
        if not d:
            return 404, {"ok": False, "msg": "这次上传已取消"}, False
        jp, pp = _up_paths(uid)
        try:
            cur = os.path.getsize(pp)
        except OSError:
            return 404, {"ok": False, "msg": "这次上传不在了"}, False
        if offset != cur:
            return 409, {"ok": False, "msg": "位置不对，从 %d 继续" % cur, "received": cur}, False
        if offset + length > d["size"]:
            return 400, {"ok": False, "msg": "收到的内容比文件大小还多"}, False
        why = check_disk(d["size"] - offset)
        if why:
            return 507, {"ok": False, "msg": why}, False
        try:
            with open(pp, "r+b") as f:
                f.seek(offset)
                read_into(rfile, f, length)
                f.flush()
                os.fsync(f.fileno())
        except Exception as ex:
            try:
                with open(pp, "r+b") as f:
                    f.truncate(offset)
            except OSError:
                pass
            return 400, {"ok": False, "msg": "上传中断：%s" % str(ex)[:120], "received": offset}, True
        got = offset + length
        d["received"], d["at"] = got, int(time.time())
        if got < d["size"]:
            _write_json(jp, d)
            return 200, {"ok": True, "received": got}, True
        m = _commit(pp, d["name"], d["size"])
        d["done"] = m["id"]
        _write_json(jp, d)
        return 200, {"ok": True, "done": True, "received": got, "item": public(m)}, True
    finally:
        lk.release()


def save_stream(rfile, length, name, by, by_name, note, group):
    """Agent 写回二进制版本：流式写临时文件，再原子 rename。"""
    ensure_dirs()
    tmp = _d("tmp", "v-" + uuid.uuid4().hex + ".part")
    try:
        with open(tmp, "wb") as f:
            read_into(rfile, f, length)
            f.flush()
            os.fsync(f.fileno())
        return _commit(tmp, name, length, by=by, by_name=by_name, note=note, group=group)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def save_bytes(data, name, by, by_name, note, group):
    ensure_dirs()
    tmp = _d("tmp", "v-" + uuid.uuid4().hex + ".part")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        return _commit(tmp, name, len(data), by=by, by_name=by_name, note=note, group=group)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


# ---------------- 清理（tick） ----------------
def cleanup(now=None):
    """删到期文件、上传残留、孤儿文件。返回 {"expired": n, "tmp": n, "orphans": n, "freed": 字节}。"""
    now = now or time.time()
    ensure_dirs()
    out = {"expired": 0, "tmp": 0, "orphans": 0, "freed": 0}
    for m in all_meta():
        exp = expires_at(m)
        if exp is not None and exp <= now:
            freed = delete(m["id"])
            if freed is not None:
                out["expired"] += 1
                out["freed"] += freed
    for n in os.listdir(_d("tmp")):
        p = _d("tmp", n)
        try:
            age = now - os.path.getmtime(p)
        except OSError:
            continue
        uid = n.split(".", 1)[0]
        if n.endswith(".json") and ID_RE.fullmatch(uid):
            d = _up_load(uid) or {}
            limit = DONE_KEEP if d.get("done") else TMP_IDLE
        else:
            limit = TMP_IDLE
        if age > limit:
            lk = _upload_locks.get(uid)
            if lk and lk.locked():
                continue
            try:
                os.remove(p)
                out["tmp"] += 1
            except OSError:
                pass
    metas = {n[:-5] for n in os.listdir(_d("meta")) if n.endswith(".json")}
    for n in os.listdir(_d("blobs")):
        p = _d("blobs", n)
        if n not in metas:
            try:
                if now - os.path.getmtime(p) > 86400:
                    out["freed"] += os.path.getsize(p)
                    os.remove(p)
                    out["orphans"] += 1
            except OSError:
                pass
    for n in os.listdir(_d("meta")):
        fid = n[:-5]
        if n.endswith(".json") and not os.path.exists(blob_path(fid)):
            try:
                if now - os.path.getmtime(_d("meta", n)) > 60:
                    os.remove(_d("meta", n))
            except OSError:
                pass
    for n in os.listdir(_d("thumbs")):
        if n[:-4] not in metas:
            try:
                os.remove(_d("thumbs", n))
            except OSError:
                pass
    if out["expired"]:
        _changes.bump("file")   # 到期删掉了文件（2026-12-02）
    return out


# ---------------- 签名链接 ----------------
def _key():
    ensure_dirs()
    p = _d("sign.key")
    try:
        with open(p, encoding="ascii") as f:
            k = f.read().strip()
        if re.fullmatch(r"[0-9a-f]{64}", k):
            if (os.stat(p).st_mode & 0o777) != 0o600:
                os.chmod(p, 0o600)
            return k.encode("ascii")
    except (OSError, ValueError):
        pass
    k = secrets.token_hex(32)
    tmp = p + ".%s.tmp" % uuid.uuid4().hex[:6]
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(k)
    os.replace(tmp, p)
    os.chmod(p, 0o600)
    return k.encode("ascii")


def sign(fid, exp):
    return hmac.new(_key(), ("files-dl:%s:%d" % (fid, int(exp))).encode("ascii"), hashlib.sha256).hexdigest()


def signed_query(fid, ttl=SIGN_TTL_DEFAULT, now=None):
    exp = int((now or time.time()) + ttl)
    return exp, "id=%s&exp=%d&sig=%s" % (fid, exp, sign(fid, exp))


def verify(fid, exp, sig, now=None):
    """返回 None（通过）或拒绝原因。"""
    if not isinstance(fid, str) or not ID_RE.fullmatch(fid):
        return "链接不对"
    if not isinstance(exp, str) or not re.fullmatch(r"[0-9]{1,12}", exp):
        return "链接不对"
    if not isinstance(sig, str) or not re.fullmatch(r"[0-9a-f]{64}", sig):
        return "链接不对"
    if not hmac.compare_digest(sign(fid, int(exp)), sig):
        return "链接签名不对"
    now = now or time.time()
    if int(exp) < now:
        return "链接已过期，请重新获取"
    if int(exp) > now + SIGN_TTL_MAX + 60:
        return "链接不对"
    return None


# ---------------- 文本 ----------------
def decode_text(b):
    """识别编码：BOM → UTF-8 → UTF-16（无 BOM 但很多 0 字节）→ GB18030 → Latin-1。截断处的半个字丢掉。
    返回 (文本, 编码)；像二进制文件时抛 ValueError。"""
    if b.startswith(codecs.BOM_UTF8):
        return _dec(b[3:], "utf-8"), "utf-8-sig"
    if b.startswith(codecs.BOM_UTF16_LE) or b.startswith(codecs.BOM_UTF16_BE):
        enc = "utf-16-le" if b.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
        return _dec(b[2:], enc), "utf-16"
    sample = b[:4096]
    if sample and sample.count(b"\x00") > len(sample) // 4:
        even, odd = sample[0::2].count(b"\x00"), sample[1::2].count(b"\x00")
        if odd > even * 2:
            return _dec(b, "utf-16-le"), "utf-16-le"
        if even > odd * 2:
            return _dec(b, "utf-16-be"), "utf-16-be"
    if b"\x00" in sample:
        raise ValueError("看起来不是文本文件")
    for enc in ("utf-8", "gb18030"):
        try:
            return _dec(b, enc, strict=True), enc
        except UnicodeDecodeError:
            continue
    return b.decode("latin-1"), "latin-1"


def _dec(b, enc, strict=False):
    try:
        return b.decode(enc)
    except UnicodeDecodeError as e:
        if e.start >= len(b) - 4:   # 只是最后被截断了半个字
            return b[:e.start].decode(enc, "strict" if strict else "replace")
        if strict:
            raise
        return b.decode(enc, "replace")


def read_text(fid, max_chars=20000):
    """返回 dict：{text, encoding, truncated, chars}。不是文本类或像二进制抛 ValueError。"""
    m = get(fid)
    if not m:
        raise LookupError("文件不在了")
    try:
        max_chars = int(max_chars)
    except (TypeError, ValueError):
        raise ValueError("max_chars 要是数字")
    max_chars = max(1, min(TEXT_MAX_CHARS, max_chars))
    e = m.get("ext") or ""
    if e not in TEXT_EXT and e not in ("py", "js", "ts", "html", "htm", "xml", "yaml", "yml", "ini", "cfg", "toml",
                                       "sql", "sh", "css", "svg", "tsv", "conf", "env", "bat", "srt", "vtt"):
        raise ValueError("「%s」不是文本文件，用 files.download_url 拿二进制" % m["name"])
    cap = max_chars * 4 + 4
    with open(blob_path(fid), "rb") as f:
        b = f.read(cap)
    text, enc = decode_text(b)
    truncated = len(text) > max_chars or m["size"] > len(b)
    text = text[:max_chars]
    return {"text": text, "encoding": enc, "truncated": truncated, "chars": len(text)}


# ---------------- 下载响应 ----------------
parse_range = _util.parse_byte_range   # 与随手记媒体共用（wbcore/util.py）


def disposition(kind, name):
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\;' else "_" for c in name) or "file"
    return '%s; filename="%s"; filename*=UTF-8\'\'%s' % (kind, ascii_name, quote(name, safe=""))


def serve(h, m, inline=False):
    """把文件 m 发给 handler h；支持 Range / If-Range / If-None-Match。inline 只对白名单类型生效。
    m 里带 "path" 时读那个文件（剪贴板图片，见 clip.serve_meta），否则读 blobs/<id>。"""
    fid = m["id"]
    e = m.get("ext") or ""
    k = kind_of(e)
    inline = bool(inline) and k != "none"
    path = m.get("path") or blob_path(fid)
    try:
        size = os.path.getsize(path)
    except OSError:
        h.send_json({"ok": False, "msg": "文件不在了"}, 404)
        return
    etag = '"%s-%x"' % (fid[:16], size)
    if k == "text" and inline:
        ctype = "text/plain; charset=" + _guess_charset(path)
    else:
        ctype = mime_of(e) if (inline or e not in DANGEROUS_EXT) else "application/octet-stream"
    if not inline and e in DANGEROUS_EXT:
        ctype = "application/octet-stream"
    rng = parse_range(h.headers.get("Range", ""), size)
    ir = h.headers.get("If-Range", "")
    if rng is not None and ir and ir.strip() != etag:
        rng = None
    common = [("Accept-Ranges", "bytes"), ("ETag", etag), ("Cache-Control", "private, no-cache"),
              ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
              ("Content-Disposition", disposition("inline" if inline else "attachment", m["name"])),
              ("Last-Modified", time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(m.get("created") or 0)))]
    if not (inline and k == "pdf"):   # Chrome 不在 sandbox 里渲染 PDF；PDF 只 inline、不带 CSP
        common.append(("Content-Security-Policy", CSP_INLINE if inline else CSP_ATTACH))
    if rng is None and h.headers.get("If-None-Match", "").strip() == etag:
        h.send_response(304)
        for kk, vv in common[:3]:
            h.send_header(kk, vv)
        h.end_headers()
        return
    if rng == "unsat":
        h.send_response(416)
        h.send_header("Content-Range", "bytes */%d" % size)
        h.send_header("Content-Length", "0")
        for kk, vv in common:
            h.send_header(kk, vv)
        h.end_headers()
        return
    start, end = (0, size - 1) if rng is None else rng
    length = end - start + 1 if size else 0
    h.send_response(206 if rng is not None else 200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(length))
    if rng is not None:
        h.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
    for kk, vv in common:
        h.send_header(kk, vv)
    h.end_headers()
    try:
        with open(path, "rb") as f:
            f.seek(start)
            left = length
            while left > 0:
                buf = f.read(min(COPY_BUF, left))
                if not buf:
                    break
                h.wfile.write(buf)
                left -= len(buf)
    except (BrokenPipeError, ConnectionResetError):
        h.close_connection = True


def _guess_charset(path):
    try:
        with open(path, "rb") as f:
            b = f.read(64 * 1024)
        _, enc = decode_text(b)
        return {"utf-8-sig": "utf-8", "utf-16": "utf-16"}.get(enc, enc)
    except Exception:
        return "utf-8"


# ---------------- 缩略图 ----------------
def thumb_path(m):
    """返回 (路径, content-type) 或 None。有 PIL 时生成 320px JPEG 缓存；没有时小图直接用原图。"""
    e = m.get("ext") or ""
    if e not in IMAGE_THUMB_EXT:
        return None
    tp = _d("thumbs", m["id"] + ".jpg")
    if os.path.isfile(tp):
        return tp, "image/jpeg"
    try:
        from PIL import Image  # 可选：没有就退回原图/图标
    except Exception:
        Image = None
    if Image is not None:
        try:
            Image.MAX_IMAGE_PIXELS = 60000000
            with Image.open(blob_path(m["id"])) as im:
                im.thumbnail((320, 320))
                if im.mode not in ("RGB", "L"):
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    try:
                        bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").split()[-1])
                    except Exception:
                        bg.paste(im.convert("RGB"))
                    im = bg
                tmp = tp + ".%s.tmp" % uuid.uuid4().hex[:6]
                im.save(tmp, "JPEG", quality=78)
                os.replace(tmp, tp)
            return tp, "image/jpeg"
        except Exception:
            pass
    if int(m.get("size") or 0) <= THUMB_RAW_MAX:
        return blob_path(m["id"]), IMAGE_EXT.get(e, "application/octet-stream")
    return None


# ---- 跨模块引用 ----
from wbcore.config import state_path  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402
