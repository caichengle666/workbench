"""随手记：存储、工作记录桥接、图片、公开分享、版本。纯标准库。

数据（运行态，不进仓库；目录 700、文件 600）都在 data/notes/：
  items/<id>.json   每篇一份（灵感/心得/日记/文章）：{id cat title body tags date created updated rev by by_name draft
                    song share versions grants}；没有总索引，坏一篇只影响一篇
  wr/<rid>.json     工作记录的「附加信息」：{id tags song share versions grants}。工作记录正文仍在内核的
                    work_records.json（wbcore/work_records.py，同一把 flock），这里不复制正文，只存随手记才有的东西
  cats.json         分类配置：有序列表 [{id, name}]（没有这个文件 = 默认 5 类）。内置 5 类的 id 不变，新分类 id 由
                    服务端生成 c-<8 位十六进制>；work（工作记录）可改名、不能删、文章不能搬进搬出
  img/<imgid>       图片内容（按文件头识别 png/jpeg/gif/webp，不认扩展名）；img/<imgid>.json {id mime size owner created}
                    owner = 这张图属于哪一篇（保存时认领），公开页只给本篇的图
                    插入的音频/视频也存这里（2026-11-28）：meta 多 kind=audio|video、name、ext；上传中的是
                    img/<uid>.part + img/<uid>.up（分块上传进度），见 media.py

工作记录在随手记里的 id 是 "wr-<32 位十六进制>"，普通随手记是 32 位十六进制。
"""
import difflib
import fcntl
import hashlib
import json
import os
import re
import secrets
import threading
import time
import uuid

from wbcore import util as _util

DEFAULT_CATS = (("idea", "灵感"), ("insight", "心得"), ("diary", "日记"), ("article", "文章"), ("work", "工作记录"))
WORK = "work"
UNCAT = "未分类"              # 文章引用的分类已经不在了（异常数据）时显示的名字
CATS_MAX = 30
CAT_NAME_LEN = 12
CAT_ID_RE = re.compile(r"[a-z]{1,16}|c-[0-9a-f]{8}")
TITLE_MAX = 200
BODY_MAX = 100000            # 正文上限（字）
REQ_MAX = 1536 * 1024        # 保存/渲染请求体上限（字节）
TAGS_MAX = 20
TAG_LEN = 24
VERSIONS_MAX = 30
IMG_MAX = 10 * 1024 * 1024
IMG_UNCLAIMED_KEEP = 2 * 86400
CREATE_PER_DAY = 30          # 每个 Agent 每天最多新建这么多篇草稿

ID_RE = re.compile(r"[0-9a-f]{32}")
WR_RE = re.compile(r"wr-([0-9a-f]{32})")
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{24,64}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
IMG_URL_RE = re.compile(r"/api/jot/img\?id=([0-9a-f]{32})")
IMG_REF_RE = re.compile(r"!\[[^\]\n]{0,300}\]\(\s*/api/jot/img\?id=([0-9a-f]{32})")
# 媒体（音频/视频）和图片存在同一处（img/），meta 多 kind=audio|video；正文里的引用见 md.MEDIA_RE
MEDIA_REF_RE = re.compile(r"::(?:audio|video)\[[^\]\n]{0,200}\]\(\s*/api/jot/media\?id=([0-9a-f]{32})\s*\)")

_lock = threading.RLock()
_cache = {}      # path -> (mtime_ns, size, data)
ROOT = None      # 测试可改成临时目录；None = state_path("data", "notes")


class Conflict(Exception):
    """保存时版本号对不上（别的窗口/设备先改了）。"""

    def __init__(self, item):
        Exception.__init__(self, "这篇在别处改过了")
        self.item = item


# ---------------- 目录 / 文件 ----------------
def root():
    return ROOT or state_path("data", "notes")


def _d(*parts):
    return os.path.join(root(), *parts)


def ensure_dirs():
    for sub in ("items", "wr", "img"):
        os.makedirs(_d(sub), exist_ok=True)
    try:
        os.chmod(root(), 0o700)
    except OSError:
        pass


def _write_json(path, obj):
    _util.atomic_write_json(path, obj)
    _cache.pop(path, None)


def _read_json(path):
    try:
        st = os.stat(path)
    except OSError:
        _cache.pop(path, None)
        return None
    hit = _cache.get(path)
    if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
        return json.loads(json.dumps(hit[2]))
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    _cache[path] = (st.st_mtime_ns, st.st_size, d)
    if len(_cache) > 20000:
        _cache.clear()
    return json.loads(json.dumps(d))


def _remove(path):
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False
    finally:
        _cache.pop(path, None)


def today():
    return user_today()


# ---------------- 校验 ----------------
def clean_text(s, n):
    s = str(s or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    return s[:n]


def clean_title(s):
    s = re.sub(r"\s+", " ", clean_text(s, TITLE_MAX * 2)).strip()
    if len(s) > TITLE_MAX:
        raise ValueError("标题太长（最多 %d 字）" % TITLE_MAX)
    return s


def clean_tags(v):
    if v in (None, ""):
        return []
    if isinstance(v, str):
        v = re.split(r"[,，;；\s#]+", v)
    if not isinstance(v, list):
        raise ValueError("标签格式不对")
    out = []
    for t in v:
        if not isinstance(t, str):
            raise ValueError("标签要是文字")
        t = re.sub(r"[\s#,，;；<>\"'`\x00-\x1f]+", "", t).strip()
        if not t:
            continue
        if len(t) > TAG_LEN:
            raise ValueError("标签「%s…」太长（每个最多 %d 字）" % (t[:8], TAG_LEN))
        if t.lower() not in [x.lower() for x in out]:
            out.append(t)
    if len(out) > TAGS_MAX:
        raise ValueError("标签太多（最多 %d 个）" % TAGS_MAX)
    return out


def clean_date(v, default=None):
    v = str(v or "").strip()
    if not v:
        return default or today()
    if not DATE_RE.fullmatch(v):
        raise ValueError("日期格式不对，要 YYYY-MM-DD")
    try:
        from datetime import date
        if date.fromisoformat(v).isoformat() != v:
            raise ValueError
    except ValueError:
        raise ValueError("日期格式不对，要 YYYY-MM-DD")
    return v


def clean_song(s):
    """配乐：{id, title, artist, album, coverArt, duration}；None/空 = 不要配乐。"""
    if not s:
        return None
    if not isinstance(s, dict):
        raise ValueError("配乐格式不对")
    sid = _nd_id(s.get("id"))
    if not sid:
        raise ValueError("曲目编号不对")
    try:
        dur = max(0, min(36000, int(s.get("duration") or 0)))
    except (TypeError, ValueError):
        dur = 0
    return {"id": sid, "title": clean_text(s.get("title"), 200).strip() or "未命名曲目",
            "artist": clean_text(s.get("artist"), 120).strip(), "album": clean_text(s.get("album"), 160).strip(),
            "coverArt": _nd_id(s.get("coverArt")), "duration": dur}


def _nd_id(v):
    v = str(v or "")
    return v if len(v) <= 256 and re.fullmatch(r"[A-Za-z0-9_.:-]+", v) else ""


def kind_of(item_id):
    if isinstance(item_id, str):
        if ID_RE.fullmatch(item_id):
            return "note"
        if WR_RE.fullmatch(item_id):
            return "work"
    return None


# ---------------- 分类（可配置，data/notes/cats.json） ----------------
def _cats_path():
    return _d("cats.json")


def _cats_default():
    return [{"id": k, "name": v} for k, v in DEFAULT_CATS]


def clean_cat_name(s):
    s = re.sub(r"\s+", " ", clean_text(s, 200)).strip()
    if not s:
        raise ValueError("分类名称不能为空")
    if len(s) > CAT_NAME_LEN:
        raise ValueError("分类名称太长（最多 %d 个字）" % CAT_NAME_LEN)
    return s


def load_cats():
    """当前分类（有序）：[{id, name}]。文件不在/坏了用默认值；work 一定在（丢了补到最后）。"""
    raw = None
    try:
        with open(_cats_path(), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = None
    out, seen = [], set()
    if isinstance(raw, list):
        for c in raw:
            if not isinstance(c, dict):
                continue
            cid, name = c.get("id"), c.get("name")
            if not isinstance(cid, str) or not CAT_ID_RE.fullmatch(cid) or cid in seen or not isinstance(name, str):
                continue
            try:
                name = clean_cat_name(name)
            except ValueError:
                continue
            seen.add(cid)
            out.append({"id": cid, "name": name})
            if len(out) >= CATS_MAX:
                break
    if not out:
        return _cats_default()
    if WORK not in seen:
        if len(out) >= CATS_MAX:
            out = out[:CATS_MAX - 1]
        out.append({"id": WORK, "name": dict(DEFAULT_CATS)[WORK]})
    return out


def cat_map():
    return {c["id"]: c["name"] for c in load_cats()}


def note_cats():
    """能写普通随手记的分类 id（除了工作记录）。"""
    return [c["id"] for c in load_cats() if c["id"] != WORK]


def cat_name(cid, cmap=None):
    return (cmap if cmap is not None else cat_map()).get(cid) or UNCAT


def default_note_cat():
    nc = note_cats()
    return "article" if "article" in nc else (nc[0] if nc else "")


class _CatsLock(object):
    """改分类：进程内 _lock + 文件锁（cats.lock），读-改-写一气呵成。"""

    def __enter__(self):
        _lock.acquire()
        try:
            ensure_dirs()
            self.f = open(_d("cats.lock"), "a")
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except BaseException:
            _lock.release()
            raise
        return self

    def __exit__(self, *a):
        try:
            fcntl.flock(self.f, fcntl.LOCK_UN)
            self.f.close()
        finally:
            _lock.release()
        return False


def _write_cats(cats):
    _util.atomic_write_json(_cats_path(), [{"id": c["id"], "name": c["name"]} for c in cats])


def _find_cat(cats, cid):
    for i, c in enumerate(cats):
        if c["id"] == cid:
            return i
    raise LookupError("这个分类不在了（可能已删除），刷新一下")


def _dup_name(cats, name, skip=None):
    n = name.casefold()
    for c in cats:
        if c["id"] != skip and c["name"].casefold() == n:
            raise ValueError("已经有叫「%s」的分类了" % c["name"])


def cat_counts():
    counts = {}
    for it in all_items():
        counts[it["cat"]] = counts.get(it["cat"], 0) + 1
    return counts


def cats_add(name):
    name = clean_cat_name(name)
    with _CatsLock():
        cats = load_cats()
        if len(cats) >= CATS_MAX:
            raise ValueError("分类最多 %d 个" % CATS_MAX)
        _dup_name(cats, name)
        used = {c["id"] for c in cats}
        while True:
            cid = "c-" + secrets.token_hex(4)
            if cid not in used:
                break
        cats.append({"id": cid, "name": name})
        _write_cats(cats)
        return cats, cid


def cats_rename(cid, name):
    name = clean_cat_name(name)
    with _CatsLock():
        cats = load_cats()
        i = _find_cat(cats, cid)
        _dup_name(cats, name, skip=cid)
        cats[i] = {"id": cid, "name": name}
        _write_cats(cats)
        return cats


def cats_move(cid, delta):
    with _CatsLock():
        cats = load_cats()
        i = _find_cat(cats, cid)
        j = max(0, min(len(cats) - 1, i + (1 if delta > 0 else -1)))
        if i != j:
            cats[i], cats[j] = cats[j], cats[i]
            _write_cats(cats)
        return cats


def cats_order(ids):
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise ValueError("ids 要是分类 id 的列表")
    with _CatsLock():
        cats = load_cats()
        if sorted(ids) != sorted(c["id"] for c in cats):
            raise ValueError("排序要包含全部分类，不多不少（分类可能刚被改过，刷新一下）")
        by = {c["id"]: c for c in cats}
        cats = [by[x] for x in ids]
        _write_cats(cats)
        return cats


def cats_delete(cid, to=""):
    """删分类。下面有文章时必须给 to（目标分类），先把文章逐篇搬过去（每篇原子写入），再从配置里去掉。
    返回 (cats, 搬了几篇)。"""
    if cid == WORK:
        raise ValueError("「工作记录」不能删除（可以改名）")
    with _CatsLock():
        cats = load_cats()
        i = _find_cat(cats, cid)
        others = [c["id"] for c in cats if c["id"] not in (cid, WORK)]
        if not others:
            raise ValueError("至少要留一个工作记录以外的分类")
        notes = [d for d in all_notes() if d.get("cat") == cid]
        if notes:
            to = str(to or "")
            if not to:
                raise ValueError("这个分类下有 %d 篇，先选一个分类把它们搬过去" % len(notes))
            if to == WORK:
                raise ValueError("文章不能搬进「工作记录」（工作记录单独存）")
            if to == cid:
                raise ValueError("目标分类不能是要删的这个")
            if to not in others:
                raise ValueError("目标分类不在了，刷新一下")
            for d in notes:
                cur = note_load(d["id"])          # 逐篇重读再写，不覆盖别处刚存的内容
                if cur and cur.get("cat") == cid:
                    cur["cat"] = to
                    _write_json(_note_path(d["id"]), cur)
        del cats[i]
        _write_cats(cats)
        return cats, len(notes)


# ---------------- 标签管理（改名/合并/删除，普通随手记 + 工作记录附加信息） ----------------
def tags_all():
    tags = {}
    for it in all_items():
        for t in it.get("tags") or []:
            k = t.casefold()
            if k not in tags:
                tags[k] = [t, 0]
            tags[k][1] += 1
    return sorted([tuple(v) for v in tags.values()], key=lambda kv: (-kv[1], kv[0]))


def _one_tag(t, what="标签"):
    if not isinstance(t, str):
        raise ValueError("%s要是文字" % what)
    r = clean_tags([t])
    if len(r) != 1:
        raise ValueError("%s不能为空" % what)
    return r[0]


def _retag(tags, old, new):
    """old（不分大小写）换成 new（None = 删掉），重名合并。返回新列表或 None（没这个标签）。"""
    ol = old.casefold()
    if not any(isinstance(t, str) and t.casefold() == ol for t in tags or []):
        return None
    out = []
    for t in tags:
        if not isinstance(t, str):
            continue
        if t.casefold() == ol:
            if new is None:
                continue
            t = new
        if t.casefold() not in [x.casefold() for x in out]:
            out.append(t)
    return out


def tags_change(old, new=None):
    """改名（new 是已有标签就是合并）或删除（new=None）。逐篇原子写入。返回改了几篇。"""
    old = _one_tag(old, "原标签")
    if new is not None:
        new = _one_tag(new, "新标签")
    n = 0
    ensure_dirs()
    with _lock:
        for name in os.listdir(_d("items")):
            if not (name.endswith(".json") and ID_RE.fullmatch(name[:-5])):
                continue
            d = note_load(name[:-5])
            if not d:
                continue
            nt = _retag(d.get("tags") or [], old, new)
            if nt is None or nt == d.get("tags"):
                continue
            d["tags"] = nt
            d["rev"] = int(d.get("rev") or 0) + 1    # 打开着的编辑器再保存会提示冲突，不会把旧标签写回来
            _write_json(_note_path(d["id"]), d)
            n += 1
        for name in os.listdir(_d("wr")):
            if not (name.endswith(".json") and ID_RE.fullmatch(name[:-5])):
                continue
            side = wr_side(name[:-5])
            nt = _retag(side.get("tags") or [], old, new)
            if nt is None or nt == side.get("tags"):
                continue
            side["tags"] = nt
            _write_json(_wr_path(name[:-5]), side)
            n += 1
    return n


# ---------------- 普通随手记 ----------------
def _note_path(nid):
    return _d("items", nid + ".json")


def note_load(nid):
    if not isinstance(nid, str) or not ID_RE.fullmatch(nid):
        return None
    d = _read_json(_note_path(nid))
    if not d or d.get("id") != nid or not isinstance(d.get("cat"), str) or d.get("cat") == WORK:
        return None      # 分类不在配置里（异常数据）照样读出来，显示为「未分类」
    d.setdefault("tags", [])
    d.setdefault("versions", [])
    d.setdefault("grants", {})
    return d


def all_notes():
    ensure_dirs()
    out = []
    for n in os.listdir(_d("items")):
        if n.endswith(".json") and ID_RE.fullmatch(n[:-5]):
            d = note_load(n[:-5])
            if d:
                out.append(d)
    return out


# ---------------- 工作记录（桥接内核 work_records，一份数据） ----------------
def _wr_path(rid):
    return _d("wr", rid + ".json")


def wr_side(rid):
    d = _read_json(_wr_path(rid)) or {}
    if d.get("id") != rid:
        d = {"id": rid}
    d.setdefault("tags", [])
    d.setdefault("versions", [])
    d.setdefault("grants", {})
    d.setdefault("song", None)
    d.setdefault("share", None)
    return d


def wr_rev(rec):
    """工作记录的版本号：记录内容的指纹（旧页面/旧接口改了它也会变，所以冲突一定检查得到）。"""
    keys = ("work_date", "customer_project", "category", "content", "result", "next_step", "reminder_date", "updated_at")
    raw = json.dumps([rec.get(k) for k in keys], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def wr_get(rid):
    for r in wr.work_records_load():
        if r["id"] == rid:
            return r
    return None


def _wr_item(rec, side):
    return {"id": "wr-" + rec["id"], "kind": "work", "cat": "work", "title": rec.get("customer_project") or "",
            "body": rec.get("content") or "", "tags": side.get("tags") or [], "date": rec.get("work_date") or "",
            "created": int(rec.get("created_at") or 0), "updated": int(rec.get("updated_at") or 0), "rev": wr_rev(rec),
            "by": "user", "by_name": "", "draft": False, "song": side.get("song"), "share": side.get("share"),
            "cover": side.get("cover") or "",
            "versions": side.get("versions") or [], "grants": side.get("grants") or {},
            "fields": {k: rec.get(k) or "" for k in ("work_date", "customer_project", "category", "content", "result",
                                                     "next_step", "reminder_date")}}


def _note_item(d):
    it = dict(d)
    it["kind"] = "note"
    it.setdefault("song", None)
    it.setdefault("share", None)
    it["cover"] = it.get("cover") or ""
    return it


def get_item(item_id):
    k = kind_of(item_id)
    if k == "note":
        d = note_load(item_id)
        return _note_item(d) if d else None
    if k == "work":
        rid = item_id[3:]
        rec = wr_get(rid)
        return _wr_item(rec, wr_side(rid)) if rec else None
    return None


def all_items():
    out = [_note_item(d) for d in all_notes()]
    try:
        recs = wr.work_records_load()
    except ValueError:
        recs = []          # 工作记录文件坏了：随手记照常，工作记录那一类先不显示
    for r in recs:
        out.append(_wr_item(r, wr_side(r["id"])))
    return out


# ---------------- 列表 / 搜索 / 归档 ----------------
def _hay(it):
    parts = [it.get("title") or "", it.get("body") or "", " ".join(it.get("tags") or []), it.get("date") or ""]
    if it.get("fields"):
        f = it["fields"]
        parts += [f.get("category") or "", f.get("result") or "", f.get("next_step") or ""]
    return "\n".join(parts).casefold()


def summary(it, public_base="", cmap=None):
    """列表用：不带正文全文、不带分享 token。"""
    if cmap is None:
        cmap = cat_map()
    sh = it.get("share") or {}
    out = {"id": it["id"], "kind": it["kind"], "cat": it["cat"], "cat_name": cat_name(it["cat"], cmap),
           "title": it.get("title") or "", "excerpt": md.plain(it.get("body") or "", 140),
           "tags": it.get("tags") or [], "date": it.get("date") or "", "created": it.get("created") or 0,
           "updated": it.get("updated") or 0, "draft": bool(it.get("draft")), "by_name": it.get("by_name") or "",
           "shared": bool(sh.get("on")), "views": int(sh.get("views") or 0) if sh else 0,
           "song": (it.get("song") or {}).get("title") if it.get("song") else "",
           "versions": len(it.get("versions") or []), "chars": len(it.get("body") or ""),
           "has_img": bool(IMG_URL_RE.search(it.get("body") or ""))}
    if it.get("fields"):
        out["sub"] = it["fields"].get("category") or ""
        out["reminder"] = it["fields"].get("reminder_date") or ""
    return out


WR_DUE = ("has", "overdue", "soon")


def _wr_match(it, wf, today, soon):
    """工作记录专用筛选（2026-11-28，补齐旧「工作记录档案」的筛选）：客户/项目、工作分类、日期范围、提醒。"""
    f = it.get("fields")
    if f is None:
        return False
    if wf.get("customer") and f.get("customer_project") != wf["customer"]:
        return False
    if wf.get("sub") and f.get("category") != wf["sub"]:
        return False
    d = it.get("date") or ""
    if wf.get("from") and d < wf["from"]:
        return False
    if wf.get("to") and d > wf["to"]:
        return False
    rd, due = f.get("reminder_date") or "", wf.get("due")
    if due == "has" and not rd:
        return False
    if due == "overdue" and not (rd and rd < today):
        return False
    if due == "soon" and not (rd and today <= rd <= soon):
        return False
    return True


def query(cat="", q="", tag="", month="", limit=50, offset=0, wf=None):
    """wf：只在 cat=work 时生效的工作记录筛选 {customer, sub, from, to, due}；cat=work 时多返回 wr:{customers, subs}。"""
    items = all_items()
    cmap = cat_map()
    counts = {k: 0 for k in cmap}
    months, tags = {}, {}
    for it in items:
        counts[it["cat"]] = counts.get(it["cat"], 0) + 1
    base = [it for it in items if not cat or it["cat"] == cat]
    for it in base:
        m = (it.get("date") or "")[:7]
        if m:
            months[m] = months.get(m, 0) + 1
        for t in it.get("tags") or []:
            tags[t] = tags.get(t, 0) + 1
    ql = (q or "").strip().casefold()
    wf = dict(wf or {}) if cat == WORK else {}
    wr_opts = None
    if cat == WORK:
        import datetime as _dt
        today = user_today()
        soon = (_dt.date.fromisoformat(today) + _dt.timedelta(days=7)).isoformat()
        cu, su = {}, {}
        for it in base:
            f = it.get("fields") or {}
            if f.get("customer_project"):
                cu[f["customer_project"]] = cu.get(f["customer_project"], 0) + 1
            if f.get("category"):
                su[f["category"]] = su.get(f["category"], 0) + 1
        wr_opts = {"customers": sorted(cu.items()), "subs": sorted(su.items())}
    rows = []
    for it in base:
        if wf and any(wf.values()) and not _wr_match(it, wf, today, soon):
            continue
        if tag and tag.lower() not in [t.lower() for t in it.get("tags") or []]:
            continue
        if month and not (it.get("date") or "").startswith(month):
            continue
        if ql and not all(w in _hay(it) for w in ql.split()):
            continue
        rows.append(it)
    rows.sort(key=lambda it: (it.get("date") or "", it.get("updated") or 0, it["id"]), reverse=True)
    total = len(rows)
    page = rows[offset:offset + limit]
    out = []
    for it in page:
        s = summary(it, cmap=cmap)
        if ql:
            s["hit"] = _snippet(it, ql)
        out.append(s)
    return {"items": out, "total": total, "counts": counts, "all": len(items),
            "months": sorted(months.items(), reverse=True), "tags": sorted(tags.items(), key=lambda kv: (-kv[1], kv[0]))[:40],
            **({"wr": wr_opts} if wr_opts is not None else {})}


def _snippet(it, ql):
    w = ql.split()[0] if ql.split() else ""
    txt = md.plain(it.get("body") or "", 100000)
    k = txt.casefold().find(w)
    if k < 0:
        return ""
    a = max(0, k - 30)
    return ("…" if a else "") + txt[a:k + len(w) + 60] + ("…" if k + len(w) + 60 < len(txt) else "")


# ---------------- 保存 ----------------
def save(payload, by="user", by_name="", aid=None):
    """新建或保存一篇。payload: {id?, cat, title, body, tags, date, rev?, fields?(工作记录)}。
    返回 item；参数不对 ValueError；不存在 LookupError；版本冲突 Conflict。"""
    if not isinstance(payload, dict):
        raise ValueError("格式不对")
    item_id = str(payload.get("id") or "")
    cat = str(payload.get("cat") or "")
    if item_id:
        k = kind_of(item_id)
        if not k:
            raise ValueError("id 不对")
        if k == "work":
            return _save_work(payload, item_id[3:])
        if cat == WORK:
            raise ValueError("「工作记录」和其他分类分开存，已有的随手记不能改成工作记录（可以新建一条工作记录）")
        return _save_note(payload, item_id, by, by_name)
    if cat == WORK:
        return _save_work(payload, "")
    if not cat or not CAT_ID_RE.fullmatch(cat):
        raise ValueError("分类不对")
    return _save_note(payload, "", by, by_name)


def _save_note(p, nid, by, by_name):
    title = clean_title(p.get("title"))
    body = p.get("body")
    if body is not None and not isinstance(body, str):
        raise ValueError("正文要是文字")
    body = clean_text(body, BODY_MAX + 1)
    if len(body) > BODY_MAX:
        raise ValueError("正文太长（最多 %d 字），可以拆成几篇" % BODY_MAX)
    if not title and not body.strip():
        raise ValueError("写点什么再保存")
    tags = clean_tags(p.get("tags"))
    cat = str(p.get("cat") or "")
    now = int(time.time())
    ensure_dirs()
    with _lock:
        if nid:
            d = note_load(nid)
            if not d:
                raise LookupError("这篇不在了（可能已删除）")
            if "rev" in p and p.get("rev") is not None and str(p.get("rev")) != str(d.get("rev")):
                raise Conflict(_note_item(d))
            # 分类：配置里有的才改；传了已删掉/不认识的分类就保持原样（分类刚被删、文章刚被搬走时不报错）
            d.update(title=title, body=body, tags=tags, cat=cat if cat in note_cats() else d["cat"],
                     date=clean_date(p.get("date"), d.get("date")), updated=now, rev=int(d.get("rev") or 0) + 1)
            if by == "user":
                d["draft"] = False      # 用户改过的 Agent 草稿就不再是草稿
        else:
            if cat not in note_cats():              # 在锁里检查：和删分类互斥，不会新建到刚删掉的分类里
                raise ValueError("分类不对（可能刚被删除，刷新一下）")
            nid = uuid.uuid4().hex
            d = {"id": nid, "cat": cat, "title": title, "body": body, "tags": tags, "date": clean_date(p.get("date")),
                 "created": now, "updated": now, "rev": 1, "by": by, "by_name": by_name, "draft": by != "user",
                 "song": None, "share": None, "versions": [], "grants": {}}
        _write_json(_note_path(nid), d)
        claim_images(nid, body)
    return _note_item(d)


def _save_work(p, rid):
    f = p.get("fields") if isinstance(p.get("fields"), dict) else {}
    payload = {k: f.get(k, "") for k in ("work_date", "customer_project", "category", "content", "result",
                                         "next_step", "reminder_date")}
    if "body" in p and "content" not in f:
        payload["content"] = p.get("body")
    if "title" in p and "customer_project" not in f:
        payload["customer_project"] = p.get("title")
    for k in ("customer_project", "category", "content", "result", "next_step"):
        if payload[k] is not None and not isinstance(payload[k], str):
            raise ValueError("工作记录的字段要是文字")
        payload[k] = clean_text(payload[k], 9000)
    if not str(payload.get("work_date") or "").strip():
        payload["work_date"] = today()
    payload["id"] = rid
    tags = clean_tags(p.get("tags")) if "tags" in p else None
    values = wr._work_record_payload(payload)          # 和旧页面同一套校验（必填、长度、日期）
    created = not rid
    lock = wr._work_records_file_lock(exclusive=True)  # 和旧接口同一把锁：读-比对-写一气呵成
    try:
        records = wr._work_records_read_unlocked()
        now = int(time.time())
        if rid:
            idx = next((i for i, r in enumerate(records) if r["id"] == rid), None)
            if idx is None:
                raise LookupError("这条工作记录不在了（可能已被删除）")
            if p.get("rev") is not None and str(p.get("rev")) != wr_rev(records[idx]):
                raise Conflict(_wr_item(records[idx], wr_side(rid)))
            values["created_at"] = records[idx]["created_at"]
            values["updated_at"] = now
            records[idx] = values
        else:
            values["id"] = rid = uuid.uuid4().hex
            values["created_at"] = values["updated_at"] = now
            records.insert(0, values)
        wr._work_records_write_unlocked(records)
    finally:
        lock.close()
    wr.emit_saved(values, created=created)   # 事件 work_record.saved（不阻塞、不抛异常）
    with _lock:
        side = wr_side(rid)
        if tags is not None:
            side["tags"] = tags
            ensure_dirs()
            _write_json(_wr_path(rid), side)
        claim_images("wr-" + rid, values.get("content") or "")
    return get_item("wr-" + rid)


def _store_side(item_id, mutate):
    """改「附加信息」（分享、配乐、版本、授权、浏览次数）。mutate(d) 改 d；返回改后的 item。"""
    ensure_dirs()
    with _lock:
        k = kind_of(item_id)
        if k == "note":
            d = note_load(item_id)
            if not d:
                raise LookupError("这篇不在了")
            mutate(d)
            _write_json(_note_path(item_id), d)
            return _note_item(d)
        if k == "work":
            rid = item_id[3:]
            rec = wr_get(rid)
            if not rec:
                raise LookupError("这条工作记录不在了")
            side = wr_side(rid)
            mutate(side)
            _write_json(_wr_path(rid), side)
            return _wr_item(rec, side)
    raise LookupError("id 不对")


def delete(item_id):
    """删除一篇（连同它的图片、分享、版本）。返回 True/False（不存在）。"""
    k = kind_of(item_id)
    with _lock:
        if k == "note":
            if not note_load(item_id):
                return False
            _remove(_note_path(item_id))
        elif k == "work":
            rid = item_id[3:]
            ok = wr.work_records_delete(rid)
            _remove(_wr_path(rid))
            if not ok:
                return False
        else:
            return False
        for im in all_images():
            if im.get("owner") == item_id:
                _remove(_d("img", im["id"]))
                _remove(_d("img", im["id"] + ".json"))
    return True


# ---------------- 配乐 ----------------
def set_song(item_id, song):
    s = clean_song(song)

    def mut(d):
        d["song"] = s
    return _store_side(item_id, mut)


# ---------------- 封面（微信/QQ 分享卡片用） ----------------
COVER_MIN = 300


def set_cover(item_id, imgid):
    """自选封面：本篇里的一张图；空 = 自动（第一张够大的图，没有就用默认封面）。"""
    imgid = str(imgid or "")
    if imgid:
        m = img_meta(imgid)
        if not m or m.get("owner") != item_id or is_media(m):
            raise ValueError("封面只能选这篇里的图片")

    def mut(d):
        d["cover"] = imgid
    return _store_side(item_id, mut)


def is_media(m):
    """meta 是音频/视频（不是图片）：图片接口、封面一律不认它们（大文件不整个读进内存）。"""
    return bool(m) and m.get("kind") in ("audio", "video")


def item_images(it):
    """本篇正文里引用、且归属本篇的图片 id（按出现顺序，去重）。"""
    out = []
    for imgid in IMG_REF_RE.findall(it.get("body") or ""):
        if imgid in out:
            continue
        m = img_meta(imgid)
        if m and m.get("owner") == it["id"] and not is_media(m):
            out.append(imgid)
    return out


def img_dims(imgid):
    """读图片宽高（只看文件头，PNG/JPEG/GIF/WebP）；读不出返回 None。"""
    m = img_meta(imgid)
    if not m:
        return None
    try:
        with open(img_path(imgid), "rb") as f:
            b = f.read(512 * 1024)
        return _dims(b)
    except OSError:
        return None


def _dims(b):
    import struct
    if b.startswith(b"\x89PNG\r\n\x1a\n") and len(b) >= 24:
        return struct.unpack(">II", b[16:24])
    if b[:6] in (b"GIF87a", b"GIF89a") and len(b) >= 10:
        return struct.unpack("<HH", b[6:10])
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP" and len(b) >= 30:
        if b[12:16] == b"VP8X":
            return (1 + int.from_bytes(b[24:27], "little"), 1 + int.from_bytes(b[27:30], "little"))
        if b[12:16] == b"VP8 " and len(b) >= 30:
            w, h = struct.unpack("<HH", b[26:30])
            return (w & 0x3fff, h & 0x3fff)
        if b[12:16] == b"VP8L" and len(b) >= 25:
            v = int.from_bytes(b[21:25], "little")
            return ((v & 0x3fff) + 1, ((v >> 14) & 0x3fff) + 1)
        return None
    if b.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(b):
            if b[i] != 0xFF:
                i += 1
                continue
            mk = b[i + 1]
            if mk in (0xD8, 0x01) or 0xD0 <= mk <= 0xD7:
                i += 2
                continue
            ln = struct.unpack(">H", b[i + 2:i + 4])[0]
            if mk in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", b[i + 5:i + 9])
                return (w, h)
            i += 2 + ln
    return None


def cover_for(it):
    """分享封面：(图片 id 或 None=默认封面, 是否用户自选)。自选的优先；否则第一张 ≥300×300 的图；都没有用默认封面。
    读不出尺寸的图照样可用（不因为解析不了就丢掉）。"""
    def big(imgid):
        d = img_dims(imgid)
        return d is None or (d[0] >= COVER_MIN and d[1] >= COVER_MIN)
    own = item_images(it)
    c = it.get("cover") or ""
    if c:
        m = img_meta(c)
        if m and m.get("owner") == it["id"] and big(c):
            return c, True
    for imgid in own:
        if big(imgid):
            return imgid, False
    return None, False


# ---------------- 公开分享 ----------------
def share_set(item_id, on, regen=False, confirm_work=False):
    """打开/关闭/重新生成公开链接。关闭即作废 token（旧链接 404），再打开是新链接。
    工作记录默认不公开：要 confirm_work=True（页面二次确认）。"""
    it = get_item(item_id)
    if not it:
        raise LookupError("这篇不在了")
    if on and it["cat"] == "work" and not confirm_work:
        raise PermissionError("工作记录默认不公开。确定要公开这条，请在弹窗里再确认一次。")

    def mut(d):
        sh = d.get("share") or {}
        if not on:
            d["share"] = None
            return
        if sh.get("on") and sh.get("token") and not regen:
            return
        d["share"] = {"on": True, "token": secrets.token_urlsafe(24), "at": int(time.time()), "views": 0, "last": 0}
    return _store_side(item_id, mut)


def find_by_token(token):
    """公开页用：token → item（分享关着、token 不对一律 None）。"""
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        return None
    hit = None
    for d in all_notes():
        sh = d.get("share") or {}
        if sh.get("on") and isinstance(sh.get("token"), str) and secrets.compare_digest(sh["token"], token):
            hit = _note_item(d)
            break
    if hit is None:
        ensure_dirs()
        for n in os.listdir(_d("wr")):
            if not (n.endswith(".json") and ID_RE.fullmatch(n[:-5])):
                continue
            side = wr_side(n[:-5])
            sh = side.get("share") or {}
            if sh.get("on") and isinstance(sh.get("token"), str) and secrets.compare_digest(sh["token"], token):
                rec = wr_get(n[:-5])
                hit = _wr_item(rec, side) if rec else None
                break
    return hit


def record_view(item_id, token):
    def mut(d):
        sh = d.get("share") or {}
        if sh.get("on") and sh.get("token") == token:
            sh["views"] = int(sh.get("views") or 0) + 1
            sh["last"] = int(time.time())
    try:
        _store_side(item_id, mut)
    except LookupError:
        pass


# ---------------- 交给 Agent 的授权 ----------------
def grant(item_id, conv):
    def mut(d):
        g = d.get("grants") if isinstance(d.get("grants"), dict) else {}
        g[conv] = int(time.time())
        d["grants"] = g
    _store_side(item_id, mut)


# ---------------- 版本（Agent 写回） ----------------
def add_version(item_id, data, by, by_name):
    """Agent 写回：存成新版本，原文不动。data: {body, title?, tags?, note?}。返回 (item, version)。"""
    body = data.get("body")
    if not isinstance(body, str):
        raise ValueError("body（新版本正文）要是文字")
    body = clean_text(body, BODY_MAX + 1)
    it = get_item(item_id)
    if not it:
        raise LookupError("这篇不在了")
    lim = 8000 if it["kind"] == "work" else BODY_MAX
    if len(body) > lim:
        raise ValueError("新版本正文太长（最多 %d 字）" % lim)
    if not body.strip():
        raise ValueError("新版本正文是空的")
    title = data.get("title")
    if title is not None:
        if not isinstance(title, str):
            raise ValueError("title 要是文字")
        title = clean_title(title)
    tags = clean_tags(data.get("tags")) if data.get("tags") not in (None, "") else None
    note = data.get("note") or ""
    if not isinstance(note, str):
        raise ValueError("note 要是文字")
    v = {"vid": uuid.uuid4().hex[:12], "body": body, "title": title, "tags": tags,
         "note": re.sub(r"\s+", " ", clean_text(note, 200)).strip(), "by": by, "by_name": by_name,
         "at": int(time.time()), "base_rev": it["rev"]}

    def mut(d):
        vs = d.get("versions") or []
        if len(vs) >= VERSIONS_MAX:
            raise OverflowError("这篇的版本已有 %d 个，请用户先删掉一些再写回" % VERSIONS_MAX)
        vs.append(v)
        d["versions"] = vs
    item = _store_side(item_id, mut)
    claim_images(item_id, body)
    return item, v


def find_version(it, vid):
    for v in it.get("versions") or []:
        if v.get("vid") == vid:
            return v
    return None


def delete_version(item_id, vid):
    def mut(d):
        vs = d.get("versions") or []
        keep = [v for v in vs if v.get("vid") != vid]
        if len(keep) == len(vs):
            raise LookupError("这个版本不在了")
        d["versions"] = keep
    return _store_side(item_id, mut)


def adopt_version(item_id, vid, rev):
    """采用某个版本：当前正文先存成一个「采用前的原文」版本（可以再采用回来），然后用版本内容覆盖。"""
    it = get_item(item_id)
    if not it:
        raise LookupError("这篇不在了")
    v = find_version(it, vid)
    if not v:
        raise LookupError("这个版本不在了")
    if rev is not None and str(rev) != str(it["rev"]):
        raise Conflict(it)
    backup = {"vid": uuid.uuid4().hex[:12], "body": it["body"], "title": it.get("title") or "",
              "tags": list(it.get("tags") or []), "note": "采用「%s」前的原文" % (v.get("by_name") or "Agent"),
              "by": "user", "by_name": "原文", "at": int(time.time()), "base_rev": it["rev"]}
    p = {"id": item_id, "rev": it["rev"], "tags": v["tags"] if v.get("tags") is not None else it.get("tags")}
    if it["kind"] == "work":
        f = dict(it["fields"])
        f["content"] = v["body"]
        p["fields"] = f
    else:
        p.update(cat=it["cat"], title=v["title"] if v.get("title") is not None else it.get("title"), body=v["body"],
                 date=it.get("date"))
    with _lock:
        new = save(p)

        def mut(d):
            vs = [x for x in (d.get("versions") or []) if x.get("vid") != vid]
            vs.append(backup)
            d["versions"] = vs[-VERSIONS_MAX:]
        return _store_side(new["id"], mut)


def diff(it, v):
    """逐行对比（改动的行里再逐字标出）。返回 [{t: same|add|del, s: 文字, parts?}]，前端渲染。"""
    a = (it.get("body") or "").split("\n")
    b = (v.get("body") or "").split("\n")
    out = []
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            for x in a[i1:i2]:
                out.append({"t": "same", "s": x})
        elif op == "delete":
            for x in a[i1:i2]:
                out.append({"t": "del", "s": x})
        elif op == "insert":
            for x in b[j1:j2]:
                out.append({"t": "add", "s": x})
        else:
            olds, news = a[i1:i2], b[j1:j2]
            for k in range(max(len(olds), len(news))):
                o = olds[k] if k < len(olds) else None
                nw = news[k] if k < len(news) else None
                if o is not None and nw is not None and len(o) + len(nw) < 4000:
                    po, pn = [], []
                    cm = difflib.SequenceMatcher(None, o, nw, autojunk=False)
                    for cop, x1, x2, y1, y2 in cm.get_opcodes():
                        if cop == "equal":
                            po.append([0, o[x1:x2]])
                            pn.append([0, nw[y1:y2]])
                        else:
                            if x2 > x1:
                                po.append([1, o[x1:x2]])
                            if y2 > y1:
                                pn.append([1, nw[y1:y2]])
                    out.append({"t": "del", "s": o, "parts": po})
                    out.append({"t": "add", "s": nw, "parts": pn})
                else:
                    if o is not None:
                        out.append({"t": "del", "s": o})
                    if nw is not None:
                        out.append({"t": "add", "s": nw})
        if len(out) > 20000:
            break
    title = None
    if v.get("title") is not None and v.get("title") != (it.get("title") or ""):
        title = {"old": it.get("title") or "", "new": v["title"]}
    tags = None
    if v.get("tags") is not None and v["tags"] != (it.get("tags") or []):
        tags = {"old": it.get("tags") or [], "new": v["tags"]}
    return {"lines": out, "title": title, "tags": tags}


# ---------------- 图片 ----------------
def sniff(head):
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif", "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None, None


def img_meta(imgid):
    if not isinstance(imgid, str) or not ID_RE.fullmatch(imgid):
        return None
    d = _read_json(_d("img", imgid + ".json"))
    if not d or d.get("id") != imgid or not os.path.isfile(_d("img", imgid)):
        return None
    return d


def img_path(imgid):
    return _d("img", imgid)


def all_images():
    ensure_dirs()
    out = []
    for n in os.listdir(_d("img")):
        if n.endswith(".json") and ID_RE.fullmatch(n[:-5]):
            d = img_meta(n[:-5])
            if d:
                out.append(d)
    return out


def img_save_stream(rfile, length, owner=None):
    """图片上传（原始字节，流式写临时文件）。返回 meta；不是图片/太大 ValueError，断线 IOError。"""
    if length <= 0:
        raise ValueError("图片是空的")
    if length > IMG_MAX:
        raise OverflowError("图片太大（最多 %d MB）" % (IMG_MAX // 1024 // 1024))
    ensure_dirs()
    imgid = uuid.uuid4().hex
    tmp = _d("img", imgid + ".part")
    try:
        left, head = length, b""
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            while left > 0:
                buf = rfile.read(min(256 * 1024, left))
                if not buf:
                    raise IOError("连接中断")
                if len(head) < 16:
                    head += buf[:16 - len(head)]
                f.write(buf)
                left -= len(buf)
            f.flush()
            os.fsync(f.fileno())
        mime, ext_ = sniff(head)
        if not mime:
            raise ValueError("只支持 PNG、JPEG、GIF、WebP 图片")
        os.replace(tmp, _d("img", imgid))
        meta = {"id": imgid, "mime": mime, "ext": ext_, "size": length, "owner": owner if kind_of(owner) else None,
                "created": int(time.time())}
        _write_json(_d("img", imgid + ".json"), meta)
        return meta
    finally:
        try:
            os.remove(tmp)
        except FileNotFoundError:
            pass


def claim_images(item_id, body):
    """保存时：正文里引用到、还没有归属的图片和音视频，归到这一篇（公开页只给本篇的）。"""
    for imgid in set(IMG_REF_RE.findall(body or "")) | set(MEDIA_REF_RE.findall(body or "")):
        m = img_meta(imgid)
        if m and not m.get("owner"):
            m["owner"] = item_id
            _write_json(_d("img", imgid + ".json"), m)


def img_url(imgid):
    return "/api/jot/img?id=" + imgid


# ---------------- Agent 新建草稿的频率 ----------------
_creates = {}


def create_allowed(aid):
    now = time.time()
    with _lock:
        rows = [t for t in _creates.get(aid, []) if now - t < 86400]
        if len(rows) >= CREATE_PER_DAY:
            _creates[aid] = rows
            return False
        rows.append(now)
        _creates[aid] = rows
        return True


# ---------------- 清理（tick） ----------------
def cleanup(now=None):
    """删：没归属、超过 2 天的图片；归属的那篇已不在的图片；工作记录已删掉的附加信息；残留临时文件。"""
    now = now or time.time()
    ensure_dirs()
    out = {"img": 0, "wr": 0, "tmp": 0}
    notes = {d["id"] for d in all_notes()}
    try:
        wrs = {r["id"] for r in wr.work_records_load()}
    except ValueError:
        return out   # 工作记录文件读不了时什么都不删
    for im in all_images():
        o = im.get("owner")
        gone = (not o and now - int(im.get("created") or 0) > IMG_UNCLAIMED_KEEP) or \
               (o and kind_of(o) == "note" and o not in notes) or (o and kind_of(o) == "work" and o[3:] not in wrs)
        if gone:
            _remove(_d("img", im["id"]))
            _remove(_d("img", im["id"] + ".json"))
            out["img"] += 1
    for n in os.listdir(_d("wr")):
        if n.endswith(".json") and ID_RE.fullmatch(n[:-5]) and n[:-5] not in wrs:
            p = _d("wr", n)
            try:
                if now - os.path.getmtime(p) > 600:
                    _remove(p)
                    out["wr"] += 1
            except OSError:
                pass
    for sub in ("items", "wr", "img"):
        for n in os.listdir(_d(sub)):
            if n.endswith(".tmp") or n.endswith(".part") or n.endswith(".up"):
                p = _d(sub, n)
                try:
                    if now - os.path.getmtime(p) > 3600:
                        os.remove(p)
                        out["tmp"] += 1
                except OSError:
                    pass
    return out


# ---- 跨模块引用 ----
from wbcore.config import state_path  # noqa: E402
from wbcore.util import user_today  # noqa: E402
from wbcore import work_records as wr  # noqa: E402
from packs.notes import md  # noqa: E402
