"""邮件附件（2026-12-02）：上传的附件、从快传选的文件、回复 / 转发时带上的原信附件。

存储：data/mail/att/（目录 700，文件 600）
  <32 位十六进制>      一个上传 / 从快传复制来的附件内容（没有扩展名，文件名只在草稿里；磁盘路径从不用用户给的名字拼）
  tmp/<32 位十六进制>.part   正在上传的内容（流式写，收齐了再 os.replace 进来）
草稿里的 atts（drafts.py 存）：
  {"id": <32 位十六进制>, "kind": "file", "src": "upload" | "files", "name", "size", "mime"}       内容在上面的文件里
  {"id": "o" + 12 位十六进制, "kind": "orig", "msg": <缓存邮件 id>, "account", "skey", "idx", "ref"?, "name", "size", "mime"}
        原信附件：缓存里只有元数据，发送时回 IMAP（按 UIDVALIDITY:UID 整封取一次再按 idx 拆）或 cloud-mail（/oss/<key>）取；
        取不到就整封不发，给中文提示（不会悄悄少一个附件发出去）。
清理：删草稿、发送成功时马上删它的附件文件；tick 每 10 分钟扫一遍：没被任何没发出的草稿引用、超过 ORPHAN_AGE（24 小时）的文件，
     和超过 24 小时的上传残留（.part）都删掉。
上限：单个文件 ONE_MAX，每封最多 N_MAX 个（cloud-mail 自己限 10 个），整封按 base64 编码后（含正文）不超过 ENC_MAX（25MB，
     Gmail / QQ 等常见上限），折合原始大小约 19MB。
"""
import mimetypes
import os
import re
import secrets as _secrets
import shutil
import threading
import time
import uuid

from wbcore import util as _util
from packs.mail import store
from packs.mail.sources import SourceError

ONE_MAX = 18 * 1024 * 1024          # 单个附件（原始大小）
ENC_MAX = 25 * 1024 * 1024          # 整封编码后的附件 + 正文
N_MAX = 20                          # 每封最多几个附件
CM_N_MAX = 10                       # cloud-mail 自己的限制（email-service.js：attachments.length > 10 报错）
NAME_MAX = 120
PENDING_MAX = 8                     # 同时进行中的上传
TMP_IDLE = 24 * 3600
ORPHAN_AGE = 24 * 3600
SWEEP_EVERY = 600
DISK_RESERVE = 256 * 1024 * 1024    # 上传后磁盘至少还剩这么多
COPY_BUF = 256 * 1024
FILE_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
ORIG_ID_RE = re.compile(r"o[0-9a-f]{12}\Z")
_lock = threading.Lock()
_last_sweep = {"at": 0.0}


class AttError(Exception):
    def __init__(self, code, msg):
        Exception.__init__(self, msg)
        self.code = code
        self.msg = msg


# ---------------------------------------------------------------- 路径
def att_dir():
    return os.path.join(store.root(), "att")


def _tmp_dir():
    return os.path.join(att_dir(), "tmp")


def ensure_dirs():
    store.ensure_dir()
    for d in (att_dir(), _tmp_dir()):
        os.makedirs(d, exist_ok=True)
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass


def file_path(fid):
    """附件内容的磁盘路径：只认 32 位十六进制 id（防目录穿越：名字从不进路径）。"""
    if not isinstance(fid, str) or not FILE_ID_RE.match(fid):
        raise AttError(400, "附件编号不对")
    return os.path.join(att_dir(), fid)


# ---------------------------------------------------------------- 大小
def enc_size(n):
    """base64（每 76 字符一行 + CRLF）编码后的大小 + 每个附件约 400 字节的 MIME 头。"""
    n = max(0, int(n or 0))
    return (n + 2) // 3 * 4 * 78 // 76 + 400


def total_enc(atts, text=""):
    return sum(enc_size(a.get("size")) for a in atts or []) + enc_size(len((text or "").encode("utf-8")))


def raw_cap():
    """给人看的「合计约 19 MB」：ENC_MAX 折回原始大小。"""
    return int(ENC_MAX * 76 / 78 * 3 / 4) - 64 * 1024


def limits():
    return {"one_max": ONE_MAX, "enc_max": ENC_MAX, "n_max": N_MAX, "cm_n_max": CM_N_MAX, "raw_cap": raw_cap()}


def check_fit(atts, add_size=0, add_n=0, text=""):
    """再加 add_n 个、共 add_size 字节的附件放得下吗？放不下 raise AttError(413 / 400, 人话)。"""
    n = len(atts or []) + add_n
    if n > N_MAX:
        raise AttError(400, "附件太多：每封最多 %d 个（现在要 %d 个）" % (N_MAX, n))
    if add_size > ONE_MAX:
        raise AttError(413, "文件太大：%s，单个附件最多 %s" % (_util.human_size(add_size), _util.human_size(ONE_MAX)))
    tot = total_enc(atts, text) + (enc_size(add_size) if add_n else 0)
    if tot > ENC_MAX:
        have = sum(int(a.get("size") or 0) for a in atts or []) + add_size
        raise AttError(413, "附件合计太大：%s，一封邮件的附件合计约 %s 以内（编码后不超过 %s，大多数邮箱的上限）。"
                       "大文件可以放「文件快传」发下载链接" % (_util.human_size(have), _util.human_size(raw_cap()),
                                                      _util.human_size(ENC_MAX)))


def _disk_ok(need):
    try:
        free = shutil.disk_usage(att_dir()).free
    except OSError:
        return False
    return free - need >= DISK_RESERVE


def guess_mime(name, fallback=""):
    """Content-Type 按扩展名猜；猜不出用原信给的（格式合格才用），再不行 application/octet-stream。"""
    t = mimetypes.guess_type("x." + _util.split_ext(name)[1])[0] if _util.split_ext(name)[1] else None
    if t:
        return t
    fb = str(fallback or "").lower().split(";")[0].strip()
    if re.fullmatch(r"[a-z0-9.+-]{1,60}/[a-z0-9.+-]{1,80}", fb) and fb not in ("text/html", "application/xhtml+xml"):
        return fb
    return "application/octet-stream"


def clean_name(name):
    return _util.clean_filename(name, NAME_MAX, 240, default="附件")


# ---------------------------------------------------------------- 上传（流式）
def new_file_id():
    return uuid.uuid4().hex


def pending_uploads():
    try:
        return [n for n in os.listdir(_tmp_dir()) if n.endswith(".part")]
    except OSError:
        return []


def precheck_upload(atts, length, text=""):
    """读请求体之前就能判断的：空、太大、太多、合计超限、磁盘不够、同时上传太多。"""
    if length <= 0:
        raise AttError(400, "文件是空的（0 字节），没有上传")
    check_fit(atts, length, 1, text)
    ensure_dirs()
    if len(pending_uploads()) >= PENDING_MAX:
        raise AttError(429, "同时上传的附件太多了，等前面的传完再加")
    if not _disk_ok(length):
        raise AttError(507, "服务器磁盘空间不够，先不上传")


def receive(rfile, length):
    """从请求体流式收 length 字节，存成一个附件文件。返回文件 id；断线 / 出错删掉残留并 raise AttError。"""
    ensure_dirs()
    fid = new_file_id()
    tmp = os.path.join(_tmp_dir(), fid + ".part")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            _util.read_into(rfile, f, length, COPY_BUF)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, file_path(fid))
        return fid
    except (IOError, OSError) as e:
        raise AttError(400, "上传中断：%s" % str(e)[:120])
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def copy_from(src_path, size):
    """把快传里的文件复制一份进来（快传那边过期 / 删除不影响已选的附件）。返回文件 id。"""
    ensure_dirs()
    if not _disk_ok(size):
        raise AttError(507, "服务器磁盘空间不够")
    fid = new_file_id()
    tmp = os.path.join(_tmp_dir(), fid + ".part")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(src_path, "rb") as src, os.fdopen(fd, "wb") as f:
            shutil.copyfileobj(src, f, COPY_BUF)
        if os.path.getsize(tmp) != size:
            raise AttError(409, "快传里的文件在复制时变了，请重新选")
        os.replace(tmp, file_path(fid))
        return fid
    except OSError as e:
        raise AttError(404, "快传里的文件读不了（%s）" % type(e).__name__)
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def remove_files(atts):
    """删一组附件的内容文件（只删 kind=file 的；原信附件没存内容）。"""
    n = 0
    for a in atts or []:
        if a.get("kind") == "file" and FILE_ID_RE.match(str(a.get("id") or "")):
            try:
                os.remove(file_path(a["id"]))
                n += 1
            except FileNotFoundError:
                pass
            except OSError as e:
                print("[mail] 附件文件没删掉：%s" % type(e).__name__, flush=True)
    return n


def file_entry(fid, name, size, src="upload"):
    nm = clean_name(name)
    return {"id": fid, "kind": "file", "src": src, "name": nm, "size": int(size), "mime": guess_mime(nm)}


# ---------------------------------------------------------------- 原信附件
def orig_entries(m, idxs=None):
    """缓存邮件 m 的（非内联）附件 -> 草稿里的原信附件条目。idxs=None 全要；给列表就只要这些（不认识的 idx 400）。"""
    have = [a for a in (m.get("atts") or []) if not a.get("inline")]
    by_idx = {a.get("idx"): a for a in have}
    if idxs is None:
        pick = have
    else:
        pick = []
        for i in idxs:
            if isinstance(i, bool) or not isinstance(i, int) or i not in by_idx:
                raise AttError(400, "原信里没有这个附件（编号 %s）" % str(i)[:20])
            if by_idx[i] not in pick:
                pick.append(by_idx[i])
    out = []
    for a in pick:
        nm = clean_name(a.get("name") or "附件")
        e = {"id": "o" + _secrets.token_hex(6), "kind": "orig", "msg": m["id"], "account": m.get("account") or "",
             "skey": str(m.get("skey") or "")[:80], "idx": int(a.get("idx")), "name": nm,
             "size": int(a.get("size") or 0), "mime": guess_mime(nm, a.get("mime"))}
        if a.get("ref"):
            e["ref"] = str(a["ref"])[:300]
        out.append(e)
    return out


def _orig_err(e_name, why):
    return SourceError("protocol", "原信附件「%s」取不到：%s。可以在草稿里去掉这个附件再发，或到邮箱网页版转发" % (e_name, why))


def _fetch_orig_group(acct, rows):
    """同一封原信的几个附件：IMAP 整封取一次再按 idx 拆；cloud-mail 逐个 /oss/<key>。返回 {附件条目 id: bytes}。"""
    from packs.mail import mime
    from packs.mail.sources import make
    out = {}
    src = make(acct, store.get_secret(acct["id"]))
    try:
        if acct.get("kind") == "imap":
            try:
                _, _, _, raw = src._raw(rows[0]["skey"])
            except SourceError as e:
                raise _orig_err(rows[0]["name"], e.msg)
            for r in rows:
                hit = mime.attachment_from_raw(raw, r["idx"])
                if not hit:
                    raise _orig_err(r["name"], "原信里已经没有这个附件")
                out[r["id"]] = hit[2]
        elif acct.get("kind") == "cloudmail":
            for r in rows:
                if not r.get("ref"):
                    raise _orig_err(r["name"], "cloud-mail 没给这个附件的下载地址（只能在 cloud-mail 网页里下载）")
                meta = [{"idx": r["idx"], "ref": r["ref"], "size": r.get("size"), "name": r["name"], "mime": r.get("mime")}]
                try:
                    out[r["id"]] = src.fetch_attachment(r["skey"], r["idx"], meta)[2]
                except SourceError as e:
                    raise _orig_err(r["name"], e.msg)
        else:
            raise _orig_err(rows[0]["name"], "这类账号取不了附件")
    finally:
        src.close()
    return out


def collect(draft):
    """发送前把草稿的附件全部准备好 -> [(文件名, mime, bytes)]（顺序同草稿）。任何一个取不到 raise SourceError（中文），
    这时一封都不发。取到后再按实际大小核一次编码后合计。"""
    atts = list(draft.get("atts") or [])
    if not atts:
        return []
    data = {}
    groups = {}
    for a in atts:
        if a.get("kind") == "file":
            try:
                with open(file_path(a["id"]), "rb") as f:
                    data[a["id"]] = f.read(ONE_MAX + 1)
            except (OSError, AttError):
                raise SourceError("config", "附件「%s」的文件不在了（可能已被清理），请在草稿里去掉它重新添加" % a.get("name"))
        elif a.get("kind") == "orig":
            groups.setdefault((a.get("account"), a.get("skey")), []).append(a)
        else:
            raise SourceError("config", "附件「%s」格式不对，请去掉重新添加" % a.get("name"))
    for (aid, _skey), rows in groups.items():
        acct = store.account(aid)
        if not acct:
            raise _orig_err(rows[0]["name"], "原信所在的邮箱账号已经删除")
        data.update(_fetch_orig_group(acct, rows))
    out = []
    for a in atts:
        b = data.get(a["id"])
        if b is None:
            raise _orig_err(a.get("name"), "没取到内容")
        if len(b) > ONE_MAX:
            raise SourceError("too_large", "附件「%s」太大（%s），单个最多 %s" % (a.get("name"), _util.human_size(len(b)),
                                                                          _util.human_size(ONE_MAX)))
        out.append((a.get("name") or "附件", guess_mime(a.get("name") or "", a.get("mime")), b))
    tot = sum(enc_size(len(b)) for _, _, b in out) + enc_size(len((draft.get("text") or "").encode("utf-8")))
    if tot > ENC_MAX:
        raise SourceError("too_large", "附件合计太大（编码后约 %s，上限 %s）：去掉一些再发" % (_util.human_size(tot),
                                                                                _util.human_size(ENC_MAX)))
    return out


def public(atts):
    """给页面 / 确认框的附件列表（不含 skey / ref 这些来源内部的东西）。"""
    return [{"id": a.get("id"), "kind": a.get("kind"), "src": a.get("src") or ("orig" if a.get("kind") == "orig" else "upload"),
             "name": a.get("name") or "附件", "size": int(a.get("size") or 0), "mime": a.get("mime") or "",
             "idx": a.get("idx") if a.get("kind") == "orig" else None} for a in atts or []]


# ---------------------------------------------------------------- 清理
def sweep(referenced, now=None, force=False):
    """删孤儿：没被引用（referenced = 还没发出的草稿里的文件 id 集合）、超过 ORPHAN_AGE 的附件文件，和超过 TMP_IDLE 的上传残留。
    每 SWEEP_EVERY 秒最多跑一次（force=True 不管）。返回 {"files": n, "tmp": n}。"""
    now = now or time.time()
    with _lock:
        if not force and now - _last_sweep["at"] < SWEEP_EVERY:
            return {"files": 0, "tmp": 0, "skipped": True}
        _last_sweep["at"] = now
    out = {"files": 0, "tmp": 0}
    if not os.path.isdir(att_dir()):
        return out
    for n in os.listdir(att_dir()):
        p = os.path.join(att_dir(), n)
        if not FILE_ID_RE.match(n) or n in referenced or not os.path.isfile(p):
            continue
        try:
            if now - os.path.getmtime(p) > ORPHAN_AGE:
                os.remove(p)
                out["files"] += 1
        except OSError:
            pass
    for n in pending_uploads():
        p = os.path.join(_tmp_dir(), n)
        try:
            if now - os.path.getmtime(p) > TMP_IDLE:
                os.remove(p)
                out["tmp"] += 1
        except OSError:
            pass
    return out
