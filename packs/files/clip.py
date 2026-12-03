"""跨设备剪贴板（文件快传包的一部分，2026-11-29）：文字和截图在手机/电脑之间互发，保留最近几十条。

数据都在 data/files/clip/（和快传同一个根目录，运行态不进仓库；目录 700、文件 600）：
  clip.json        {"version": 1, "rev": 修改序号, "items": [新的在前]}；进程锁 + 文件锁 + 原子写，坏了当空的（先改名备份）
  img/<id>.<ext>   图片内容（png / jpg / webp / gif，按魔数认，不信请求头）
  thumbs/<id>.jpg  缩略图缓存（只在有 PIL 时生成）

每条：{id, kind: text|image, text, mime, ext, size, device, by, created, pinned, seq}
  - 文字最多 TEXT_MAX 字节（UTF-8），图片最多 IMAGE_MAX 字节。
  - 未置顶的最多 MAX_ITEMS 条，超出删最旧的（连同图片）；置顶的不计入，但最多 PIN_MAX 条。
  - 自动过期：设置 files_clip_keep_days（默认 7，0 = 不过期），置顶的不过期。
  - rev 每次增删改都 +1；页面拿 ?since=<rev> 轮询，没变就不回列表。
"""
import json
import os
import re
import threading
import time
import uuid

from wbcore import util as _util
from wbcore import changes as _changes

TEXT_MAX = 64 * 1024
IMAGE_MAX = 10 * 1024 * 1024
MAX_ITEMS = 50
PIN_MAX = 50
JSON_BODY_MAX = 512 * 1024          # POST 文字时 JSON 请求体上限（64KB 文字转义后也放得下）
ID_RE = re.compile(r"[0-9a-f]{32}")
MIME_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
EXT_MIME = {v: k for k, v in MIME_EXT.items()}
COPY_BUF = 256 * 1024

_lock = threading.RLock()


# ---------------- 目录 ----------------
def root():
    return os.path.join(core.root(), "clip")


def _d(*parts):
    return os.path.join(root(), *parts)


def ensure_dirs():
    for sub in ("img", "thumbs"):
        os.makedirs(_d(sub), exist_ok=True)
    for p in (core.root(), root()):
        try:
            os.chmod(p, 0o700)
        except OSError:
            pass


def _file():
    return _d("clip.json")


def img_path(it):
    return _d("img", "%s.%s" % (it["id"], it.get("ext") or "bin"))


def keep_days():
    return core.setting("files_clip_keep_days")


def notify_on():
    return bool(core.setting("files_clip_notify"))


# ---------------- 识别 ----------------
def sniff(head):
    """按魔数认图片类型 -> mime 或 None。"""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def device_of(ua):
    """按 UA 粗分来源设备。"""
    ua = str(ua or "")
    if re.search(r"iPhone|iPod", ua):
        return "iPhone"
    if "iPad" in ua:
        return "iPad"
    if "Android" in ua:
        return "Android"
    if "Windows" in ua:
        return "Windows"
    if re.search(r"Macintosh|Mac OS X", ua):
        return "Mac"
    if "Linux" in ua or "CrOS" in ua:
        return "Linux"
    return "浏览器"


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(s):
    """去掉控制字符（保留换行和 Tab），统一换行；返回 (文本, 错误)。"""
    if not isinstance(s, str):
        return None, "text 要是字符串"
    s = _CTRL.sub("", s.replace("\r\n", "\n").replace("\r", "\n"))
    if not s.strip():
        return None, "内容是空的"
    if len(s.encode("utf-8")) > TEXT_MAX:
        return None, "文字太长：%s，最多 %s" % (core.human(len(s.encode("utf-8"))), core.human(TEXT_MAX))
    return s, None


# ---------------- 存储 ----------------
def _empty():
    return {"version": 1, "rev": 0, "items": []}


def _valid_item(it):
    if not isinstance(it, dict) or not ID_RE.fullmatch(str(it.get("id") or "")):
        return False
    if it.get("kind") == "text":
        return isinstance(it.get("text"), str)
    if it.get("kind") == "image":
        return it.get("ext") in EXT_MIME
    return False


def _load():
    """读 clip.json；不存在 = 空；坏了先改名备份再当空的。调用方持锁。"""
    p = _file()
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or not isinstance(d.get("items"), list):
            raise ValueError("形状不对")
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError) as e:
        print("[files] 剪贴板数据读不出来（%s），当作空的" % str(e)[:80], flush=True)
        try:
            os.replace(p, "%s.bad-%d" % (p, int(time.time())))
        except OSError:
            pass
        return _empty()
    try:
        rev = int(d.get("rev") or 0)
    except (TypeError, ValueError):
        rev = 0
    return {"version": 1, "rev": max(0, rev), "items": [it for it in d["items"] if _valid_item(it)]}


def _save(d):
    _util.atomic_write_json(_file(), d, makedirs=True)


class _Tx(object):
    """with _Tx() as d: 改 d；退出时 rev+1 并写盘（没改就设 d["_nochange"]=True）。进程锁 + 文件锁。"""

    def __enter__(self):
        ensure_dirs()
        _lock.acquire()
        try:
            self.fl = _util.FileLock(_d("clip.lock"))
            self.fl.__enter__()
        except Exception:
            _lock.release()
            raise
        self.d = _load()
        return self.d

    def __exit__(self, et, ev, tb):
        try:
            if et is None and not self.d.pop("_nochange", False):
                self.d["rev"] = int(self.d.get("rev") or 0) + 1
                _save(self.d)
        finally:
            try:
                self.fl.__exit__(None, None, None)
            finally:
                _lock.release()
        return False


def _remove_files(it):
    if it.get("kind") != "image":
        return
    for p in (img_path(it), _d("thumbs", it["id"] + ".jpg")):
        try:
            os.remove(p)
        except OSError:
            pass


def _prune(d, now):
    """过期 + 超出条数：返回被删的条目（调用方在锁外删文件也行，这里直接删）。"""
    kd = keep_days()
    gone = []
    keep = []
    unpinned = 0
    for it in d["items"]:          # 新的在前
        if it.get("pinned"):
            keep.append(it)
            continue
        if kd and int(it.get("created") or 0) + kd * 86400 <= now:
            gone.append(it)
            continue
        unpinned += 1
        if unpinned > MAX_ITEMS:
            gone.append(it)
            continue
        keep.append(it)
    d["items"] = keep
    for it in gone:
        _remove_files(it)
    return gone


def public(it):
    out = {"id": it["id"], "kind": it["kind"], "device": it.get("device") or "", "by": it.get("by") or "user",
           "created": int(it.get("created") or 0), "pinned": bool(it.get("pinned")), "seq": int(it.get("seq") or 0)}
    if it["kind"] == "text":
        out["text"] = it["text"]
        out["chars"] = len(it["text"])
    else:
        out.update({"mime": EXT_MIME.get(it.get("ext"), "application/octet-stream"), "ext": it.get("ext"),
                    "size": int(it.get("size") or 0), "w": it.get("w") or 0, "h": it.get("h") or 0})
    return out


def listing(since=None, now=None):
    """-> {rev, changed, items}；since 等于当前 rev 时 changed=False、items 为空。顺手做过期清理。"""
    now = now or time.time()
    with _Tx() as d:
        gone = _prune(d, now)
        if not gone:
            d["_nochange"] = True
        rev = d["rev"] + (1 if gone else 0)
        items = [public(it) for it in d["items"]]
    if since is not None and str(since) == str(rev):
        return {"rev": rev, "changed": False, "items": []}
    return {"rev": rev, "changed": True, "items": items}


def get(cid):
    if not isinstance(cid, str) or not ID_RE.fullmatch(cid):
        return None
    with _lock:
        ensure_dirs()
        with _util.FileLock(_d("clip.lock")):
            d = _load()
    for it in d["items"]:
        if it["id"] == cid:
            return it
    return None


def _add(it):
    with _Tx() as d:
        it["seq"] = d["rev"] + 1
        d["items"].insert(0, it)
        _prune(d, time.time())
        if not any(x["id"] == it["id"] for x in d["items"]):   # 理论上不会（新的在最前）
            raise ValueError("没存上")
    return it


def add_text(text, device, by="user"):
    """-> (状态码, dict)。"""
    s, why = clean_text(text)
    if why:
        return (413 if "太长" in why else 400), {"ok": False, "msg": why}
    it = {"id": uuid.uuid4().hex, "kind": "text", "text": s, "device": str(device or "")[:40], "by": str(by or "user")[:80],
          "created": int(time.time()), "pinned": False}
    _add(it)
    return 200, {"ok": True, "item": public(it)}


def _img_size(mime, head):
    """尽量从文件头读出宽高（只为页面占位）；读不出给 (0, 0)。"""
    try:
        if mime == "image/png" and len(head) >= 24:
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
        if mime == "image/gif" and len(head) >= 10:
            return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
    except Exception:
        pass
    return 0, 0


def add_image_stream(rfile, length, declared, device, by="user"):
    """浏览器 POST 的原始图片字节：边读边写临时文件，读完按魔数认类型。-> (状态码, dict, 请求体是否读完)。"""
    declared = str(declared or "").split(";", 1)[0].strip().lower()
    if declared == "image/jpg":
        declared = "image/jpeg"
    if declared not in MIME_EXT:
        return 415, {"ok": False, "msg": "只支持 PNG / JPEG / WebP / GIF 图片"}, False
    if length <= 0:
        return 400, {"ok": False, "msg": "图片是空的"}, False
    if length > IMAGE_MAX:
        return 413, {"ok": False, "msg": "图片太大：%s，最多 %s" % (core.human(length), core.human(IMAGE_MAX))}, False
    why = core.check_disk(length)
    if why:
        return 507, {"ok": False, "msg": why}, False
    ensure_dirs()
    tmp = _d("img", ".up-%s.part" % uuid.uuid4().hex)
    head = b""
    try:
        with open(tmp, "wb") as f:
            left = length
            while left > 0:
                buf = rfile.read(min(COPY_BUF, left))
                if not buf:
                    raise IOError("连接中断")
                if len(head) < 64:
                    head += buf[:64 - len(head)]
                f.write(buf)
                left -= len(buf)
            f.flush()
            os.fsync(f.fileno())
        mime = sniff(head)
        if not mime:
            return 415, {"ok": False, "msg": "内容不是 PNG / JPEG / WebP / GIF 图片"}, True
        w, h = _img_size(mime, head)
        it = {"id": uuid.uuid4().hex, "kind": "image", "ext": MIME_EXT[mime], "size": length, "w": w, "h": h,
              "device": str(device or "")[:40], "by": str(by or "user")[:80], "created": int(time.time()), "pinned": False}
        os.replace(tmp, img_path(it))
        try:
            os.chmod(img_path(it), 0o600)
        except OSError:
            pass
        try:
            _add(it)
        except Exception:
            _remove_files(it)
            raise
        return 200, {"ok": True, "item": public(it)}, True
    except IOError as e:
        return 400, {"ok": False, "msg": "上传中断：%s" % str(e)[:80]}, True
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def set_pinned(cid, on):
    with _Tx() as d:
        hit = next((it for it in d["items"] if it["id"] == cid), None)
        if not hit:
            d["_nochange"] = True
            raise LookupError("这条不在了（可能已过期或被删除）")
        if bool(on) == bool(hit.get("pinned")):
            d["_nochange"] = True
            return public(hit)
        if on and sum(1 for it in d["items"] if it.get("pinned")) >= PIN_MAX:
            d["_nochange"] = True
            raise ValueError("置顶的最多 %d 条，先取消几条" % PIN_MAX)
        hit["pinned"] = bool(on)
        if not on:
            _prune(d, time.time())
        return public(hit)


def delete(cid):
    with _Tx() as d:
        hit = next((it for it in d["items"] if it["id"] == cid), None)
        if not hit:
            d["_nochange"] = True
            return False
        d["items"] = [it for it in d["items"] if it["id"] != cid]
        _remove_files(hit)
    return True


def clear():
    """清空未置顶的，返回删了几条。"""
    with _Tx() as d:
        gone = [it for it in d["items"] if not it.get("pinned")]
        if not gone:
            d["_nochange"] = True
            return 0
        d["items"] = [it for it in d["items"] if it.get("pinned")]
        for it in gone:
            _remove_files(it)
    return len(gone)


def cleanup(now=None):
    """tick：过期清理 + 删没有记录的图片 / 缩略图 / 中断的临时文件。返回删了几条记录。"""
    now = now or time.time()
    if not os.path.isdir(root()):
        return 0
    with _Tx() as d:
        gone = _prune(d, now)
        if not gone:
            d["_nochange"] = True
        ids = {it["id"] for it in d["items"]}
        for sub in ("img", "thumbs"):
            for n in os.listdir(_d(sub)):
                p = _d(sub, n)
                fid = n.split(".", 1)[0]
                stale = n.startswith(".up-") and now - _mtime(p) > 3600
                if stale or (not n.startswith(".") and fid not in ids and now - _mtime(p) > 60):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
    if gone:
        _changes.bump("clip")   # 过期清掉了几条（2026-12-02）
    return len(gone)


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0


def thumb(it):
    """-> (路径, content-type)；有 PIL 生成 320px JPEG 缓存，没有就给原图。"""
    tp = _d("thumbs", it["id"] + ".jpg")
    if os.path.isfile(tp):
        return tp, "image/jpeg"
    src = img_path(it)
    if it.get("ext") != "gif":
        try:
            from PIL import Image  # 可选
            Image.MAX_IMAGE_PIXELS = 60000000
            with Image.open(src) as im:
                im.thumbnail((640, 640))
                if im.mode not in ("RGB", "L"):
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    rgba = im.convert("RGBA")
                    bg.paste(rgba, mask=rgba.split()[-1])
                    im = bg
                tmp = tp + ".%s.tmp" % uuid.uuid4().hex[:6]
                im.save(tmp, "JPEG", quality=80)
                os.replace(tmp, tp)
            return tp, "image/jpeg"
        except Exception:
            pass
    return src, EXT_MIME.get(it.get("ext"), "application/octet-stream")


def serve_meta(it):
    """给 core.serve 用的「伪元数据」：文件名 + 扩展名 + 时间 + 路径。"""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(int(it.get("created") or 0)))
    return {"id": it["id"], "name": "剪贴板-%s.%s" % (stamp, it["ext"]), "ext": it["ext"],
            "created": int(it.get("created") or 0), "path": img_path(it)}


from packs.files import core  # noqa: E402
