"""随手记插入的音频/视频：分块上传（流式写盘）、按文件头校验类型、Range 播放。纯标准库。

存储和图片同一处（data/notes/img/），meta 多 kind=audio|video、name、ext；归属规则和图片一样：上传时带 owner
（必须是已存在的那篇）或保存时认领（正文里引用到、还没归属的才认领），公开页只给「归属本篇且正文里引用到」的；
删文章时一起删；没归属的 2 天后清理。

上传分块（Cloudflare 免费版单请求 100MB，视频最大 300MB，所以和文件快传一样分块）：
  init {kind, name, size, owner?} → {uid, chunk}   先查扩展名、大小上限、磁盘余量（剩余 < 1GB 拒绝）
  chunk?uid=&offset=  原始字节，offset 必须等于已收到的字节数（断了就 status 查进度从那里续传）；收齐后按文件头校验类型，
                      对了才转正（img/<uid> + img/<uid>.json），不对删掉返回 400
  status?uid=         → {received, size}
"""
import json
import os
import re
import shutil
import threading
import time
import uuid

from wbcore import util as _util

AUDIO_MAX = 50 * 1024 * 1024
VIDEO_MAX = 300 * 1024 * 1024
DISK_RESERVE = 1024 * 1024 * 1024      # 磁盘剩余少于 1GB（算上这个文件）就不收
CHUNK_SIZE = 8 * 1024 * 1024
CHUNK_MAX = 16 * 1024 * 1024
COPY_BUF = 256 * 1024
EXTS = {"audio": ("mp3", "m4a", "aac", "ogg", "oga", "wav", "flac"), "video": ("mp4", "webm", "mov", "m4v")}
LIMIT = {"audio": AUDIO_MAX, "video": VIDEO_MAX}
UID_RE = re.compile(r"[0-9a-f]{32}")

_locks = {}
_locks_lock = threading.Lock()


def _uid_lock(uid):
    with _locks_lock:
        lk = _locks.get(uid)
        if lk is None:
            if len(_locks) > 2000:
                _locks.clear()
            lk = _locks[uid] = threading.Lock()
        return lk


def disk_free():
    """磁盘剩余字节；测试里 mock 这个函数模拟磁盘不足。"""
    core.ensure_dirs()
    return shutil.disk_usage(core.root()).free


human = _util.human_size


def check_disk(need):
    try:
        free = disk_free()
    except OSError:
        return "读不到服务器磁盘空间，先别传大文件"
    if free - need < DISK_RESERVE:
        return "服务器磁盘快满了（剩 %s，要留 1 GB 余量），先清理一些文件再传" % human(free)
    return None


def clean_name(name):
    name = re.sub(r"[\x00-\x1f\x7f/\\<>\"'`]+", "", str(name or "")).strip()
    return name[-120:] or "未命名"


def ext_of(name):
    m = re.search(r"\.([A-Za-z0-9]{1,5})$", name or "")
    return m.group(1).lower() if m else ""


def sniff(head, kind):
    """按文件头认类型：返回 (mime, ext) 或 (None, None)。不认扩展名。"""
    if kind == "audio":
        if head[:3] == b"ID3":
            return "audio/mpeg", "mp3"
        if head[:4] == b"fLaC":
            return "audio/flac", "flac"
        if head[:4] == b"OggS":
            return "audio/ogg", "ogg"
        if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
            return "audio/wav", "wav"
        if head[4:8] == b"ftyp":
            return "audio/mp4", "m4a"
        if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0:
            return "audio/aac", "aac"                    # ADTS：layer 位 = 00
        if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0 and (head[1] & 0x06) != 0:
            return "audio/mpeg", "mp3"                   # MPEG 音频帧同步
        return None, None
    if kind == "video":
        if head[4:8] == b"ftyp":
            brand = head[8:12]
            if brand == b"qt  ":
                return "video/quicktime", "mov"
            return "video/mp4", "mp4"
        if head[:4] == b"\x1a\x45\xdf\xa3":
            return "video/webm", "webm"
        return None, None
    return None, None


def _up_path(uid):
    return core._d("img", uid + ".up")


def _part_path(uid):
    return core._d("img", uid + ".part")


def _read_up(uid):
    try:
        with open(_up_path(uid), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("uid") == uid else None
    except (OSError, ValueError):
        return None


def init(p):
    """开始上传。返回 (code, dict)。"""
    kind = p.get("kind")
    if kind not in ("audio", "video"):
        return 400, {"ok": False, "msg": "kind 只能是 audio 或 video"}
    name = clean_name(p.get("name"))
    ext = ext_of(name)
    if ext not in EXTS[kind]:
        return 400, {"ok": False, "msg": "只支持 %s" % ("mp3/m4a/aac/ogg/wav/flac 音频" if kind == "audio" else "mp4/webm/mov 视频")}
    try:
        size = int(p.get("size"))
    except (TypeError, ValueError):
        return 400, {"ok": False, "msg": "size 要是字节数"}
    if size <= 0:
        return 400, {"ok": False, "msg": "文件是空的"}
    if size > LIMIT[kind]:
        return 413, {"ok": False, "msg": "%s太大（单个最多 %d MB）" % ("音频" if kind == "audio" else "视频", LIMIT[kind] // 1024 // 1024)}
    why = check_disk(size)
    if why:
        return 507, {"ok": False, "msg": why, "disk": True}
    owner = str(p.get("owner") or "")
    if owner and not core.get_item(owner):
        owner = ""
    core.ensure_dirs()
    uid = uuid.uuid4().hex
    fd = os.open(_part_path(uid), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    core._write_json(_up_path(uid), {"uid": uid, "kind": kind, "name": name, "ext": ext, "size": size, "owner": owner,
                                    "created": int(time.time())})
    return 200, {"ok": True, "uid": uid, "chunk": CHUNK_SIZE, "size": size}


def status(uid):
    if not isinstance(uid, str) or not UID_RE.fullmatch(uid):
        return 404, {"ok": False, "msg": "这次上传不在了"}
    up = _read_up(uid)
    if not up:
        return 404, {"ok": False, "msg": "这次上传不在了（可能已过期），重新选文件"}
    try:
        got = os.path.getsize(_part_path(uid))
    except OSError:
        return 404, {"ok": False, "msg": "这次上传不在了"}
    return 200, {"ok": True, "received": got, "size": up["size"]}


def _drop(uid):
    for pth in (_part_path(uid), _up_path(uid)):
        try:
            os.remove(pth)
        except FileNotFoundError:
            pass


def chunk(uid, offset, length, rfile):
    """收一块。返回 (code, dict, 是否要关连接)。"""
    if not isinstance(uid, str) or not UID_RE.fullmatch(uid):
        return 404, {"ok": False, "msg": "这次上传不在了"}, True
    if length <= 0 or length > CHUNK_MAX:
        return 400, {"ok": False, "msg": "分块大小不对（1 字节到 16 MB）"}, True
    lk = _uid_lock(uid)
    if not lk.acquire(timeout=30):
        return 409, {"ok": False, "msg": "这次上传正在写，稍后再试"}, True
    try:
        up = _read_up(uid)
        if not up:
            return 404, {"ok": False, "msg": "这次上传不在了（可能已过期），重新选文件"}, True
        try:
            got = os.path.getsize(_part_path(uid))
        except OSError:
            return 404, {"ok": False, "msg": "这次上传不在了"}, True
        if offset != got:
            return 409, {"ok": False, "msg": "进度对不上", "received": got}, True
        if got + length > up["size"]:
            return 400, {"ok": False, "msg": "比声明的大小多"}, True
        why = check_disk(length)
        if why:
            return 507, {"ok": False, "msg": why, "disk": True}, True
        left = length
        with open(_part_path(uid), "r+b") as f:
            f.seek(got)
            try:
                while left > 0:
                    buf = rfile.read(min(COPY_BUF, left))
                    if not buf:
                        break
                    f.write(buf)
                    left -= len(buf)
            finally:
                f.flush()
                if left:
                    f.truncate(got + length - left)   # 断在半块：保留已收到的，客户端查 status 续传
        if left:
            return 400, {"ok": False, "msg": "上传中断", "received": got + length - left}, True
        got += length
        if got < up["size"]:
            return 200, {"ok": True, "received": got, "size": up["size"]}, False
        return _finish(uid, up)
    finally:
        lk.release()


def _finish(uid, up):
    with open(_part_path(uid), "rb") as f:
        head = f.read(64)
    mime, ext = sniff(head, up["kind"])
    if not mime:
        _drop(uid)
        return 400, {"ok": False, "msg": "文件内容不是支持的%s格式（%s）" % (
            "音频" if up["kind"] == "audio" else "视频",
            "mp3/m4a/aac/ogg/wav/flac" if up["kind"] == "audio" else "mp4/webm/mov")}, False
    owner = up.get("owner") or ""
    if owner and not core.get_item(owner):
        owner = ""
    with open(_part_path(uid), "rb+") as f:
        os.fsync(f.fileno())
    os.replace(_part_path(uid), core._d("img", uid))
    meta = {"id": uid, "kind": up["kind"], "mime": mime, "ext": ext, "size": up["size"], "name": up["name"],
            "owner": owner or None, "created": int(time.time())}
    core._write_json(core._d("img", uid + ".json"), meta)
    try:
        os.remove(_up_path(uid))
    except FileNotFoundError:
        pass
    title = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", up["name"]).replace("[", "(").replace("]", ")")[:60].strip() or "未命名"
    url = media_url(uid)
    return 200, {"ok": True, "done": True, "id": uid, "url": url, "kind": up["kind"], "mime": mime, "size": up["size"],
                 "markdown": "::%s[%s](%s)" % (up["kind"], title, url)}, False


def media_url(mid):
    return "/api/jot/media?id=" + mid


def meta(mid):
    m = core.img_meta(mid)
    return m if core.is_media(m) else None


def item_media_ids(it):
    """本篇正文里引用、且归属本篇的音视频 id。"""
    out = []
    for mid in core.MEDIA_REF_RE.findall(it.get("body") or ""):
        if mid in out:
            continue
        m = meta(mid)
        if m and m.get("owner") == it["id"]:
            out.append(mid)
    return out


def describe(it):
    """给 Agent 看的媒体清单：[{type, title, source, …}]（notes.read 用；不含地址/令牌）。"""
    out = []
    for kind, title, ref, r in md.media_lines(it.get("body") or ""):
        row = {"type": md.KIND_NAME[kind], "title": title or "（无标题）"}
        if r[0] == "upload":
            m = meta(r[1])
            row["source"] = "上传"
            if m and m.get("owner") in (it["id"], None):
                row["file"] = "%s，%s" % ((m.get("ext") or "").upper(), human(m.get("size")))
            else:
                row["missing"] = True
        elif r[0] == "song":
            row["source"] = "曲库"
        else:
            row["source"] = r[1]["name"]
            row["link"] = ref
        row["text"] = "%s「%s」（%s%s）" % (row["type"], row["title"], row["source"],
                                        ("，" + row["file"]) if row.get("file") else ("，文件已不在" if row.get("missing") else ""))
        out.append(row)
    return out


parse_range = _util.parse_byte_range   # 与文件快传共用（wbcore/util.py）


def serve(h, m, public=False):
    """把音视频发给浏览器：Range、nosniff、sandbox CSP、不缓存公开的。"""
    path = core.img_path(m["id"])
    try:
        size = os.path.getsize(path)
    except OSError:
        h.send_response(404)
        h.send_header("Content-Length", "0")
        h.end_headers()
        return
    etag = '"%s-%x"' % (m["id"][:16], size)
    rng = parse_range(h.headers.get("Range", ""), size)
    ir = h.headers.get("If-Range", "")
    if rng is not None and ir and ir.strip() != etag:
        rng = None
    common = [("Accept-Ranges", "bytes"), ("ETag", etag), ("X-Content-Type-Options", "nosniff"),
              ("Content-Security-Policy", "default-src 'none'; sandbox"), ("Referrer-Policy", "no-referrer"),
              ("Cache-Control", "private, no-store" if public else "private, max-age=3600"),
              ("Content-Disposition", "inline")]
    if public:
        common.append(("X-Robots-Tag", "noindex, nofollow"))
    if rng == "unsat":
        h.send_response(416)
        h.send_header("Content-Range", "bytes */%d" % size)
        h.send_header("Content-Length", "0")
        for k, v in common:
            h.send_header(k, v)
        h.end_headers()
        return
    start, end = (0, size - 1) if rng is None else rng
    length = end - start + 1 if size else 0
    h.send_response(206 if rng is not None else 200)
    h.send_header("Content-Type", m.get("mime") or "application/octet-stream")
    h.send_header("Content-Length", str(length))
    if rng is not None:
        h.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
    for k, v in common:
        h.send_header(k, v)
    h.end_headers()
    if h.command == "HEAD":
        return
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


from packs.notes import core, md  # noqa: E402
