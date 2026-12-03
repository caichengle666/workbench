"""邮箱的存储：账号配置、密钥、本地邮件缓存（sqlite3）。

数据都在 data/mail/（运行态，不进仓库）：
  accounts.json   账号配置 + 本包设置（不含任何密码），0600，进程锁 + 文件锁 + 原子写；进备份「插件」类
  secrets.json    {账号 id: {"password": …} 或 {"oauth": {"refresh_token", "scope"}}，"_google": {"client_secret"}}，
                  0600；进备份「密钥和登录信息」类（用户勾选才带）
  cache.sqlite3   邮件缓存（信头、摘要、正文、内联小图、同步游标、交给 Agent 的记录），不进备份，删了会重新同步；
                  2026-12-03 起多一张 trashed：移到服务器垃圾箱的邮件的缓存行和撤销信息（保留 TRASH_KEEP 秒，撤销时原样放回）
  access.log      Agent / 插件读邮件的审计（时间、调用方、能力、邮件 id，不记内容）

接口永远不回传密码 / 令牌 / 客户端密钥：public_account() 只给 has_secret，设置只给 has_secret。
"""
import json
import os
import re
import secrets as _secrets
import sqlite3
import threading
import time

from wbcore import util as _util
from wbcore import changes as _changes

ROOT = None   # 测试可改成临时目录；None = state_path("data", "mail")
ACCOUNTS_MAX = 20
ID_RE = re.compile(r"a[0-9a-f]{8}\Z")
MSG_ID_RE = re.compile(r"m[0-9a-f]{23}\Z")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}\Z")
PALETTE = ["#2563eb", "#dc2626", "#16a34a", "#d97706", "#9333ea", "#0891b2", "#db2777", "#4f46e5", "#65a30d", "#0f766e"]
INTERVALS = (2, 5, 10, 15, 30, 60, 120, 360, 1440)       # 分钟
DEFAULT_SETTINGS = {"agent_read": False, "cache_mb": 512, "google_client_id": ""}
CACHE_MB_RANGE = (50, 20480)
PASSWORD_MAX = 512

_lock = threading.RLock()
_db = {"path": None, "conn": None}
_db_lock = threading.RLock()


def root():
    return ROOT or state_path("data", "mail")


def _p(name):
    return os.path.join(root(), name)


def ensure_dir():
    os.makedirs(root(), exist_ok=True)
    try:
        os.chmod(root(), 0o700)
    except OSError:
        pass


# ---------------------------------------------------------------- 账号配置
def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, type(default)) else default
    except FileNotFoundError:
        return default
    except Exception:
        # 坏了：改名留证据，当空的（不覆盖原文件内容）
        try:
            os.replace(path, "%s.bad-%d" % (path, int(time.time())))
        except OSError:
            pass
        print("[mail] %s 坏了，已改名备份后当空的" % os.path.basename(path), flush=True)
        return default


def load_all():
    d = _read_json(_p("accounts.json"), {})
    accts = [a for a in (d.get("accounts") or []) if isinstance(a, dict) and ID_RE.match(str(a.get("id") or ""))]
    st = dict(DEFAULT_SETTINGS)
    if isinstance(d.get("settings"), dict):
        st["agent_read"] = d["settings"].get("agent_read") is True
        try:
            st["cache_mb"] = max(CACHE_MB_RANGE[0], min(CACHE_MB_RANGE[1], int(d["settings"].get("cache_mb") or 512)))
        except (TypeError, ValueError):
            pass
        gid = d["settings"].get("google_client_id")
        st["google_client_id"] = gid[:250] if isinstance(gid, str) else ""
    return {"accounts": accts, "settings": st}


def _save_all(d):
    ensure_dir()
    _util.atomic_write_json(_p("accounts.json"), {"version": 1, "accounts": d["accounts"], "settings": d["settings"]},
                            indent=1)


def accounts():
    return load_all()["accounts"]


def account(aid):
    for a in accounts():
        if a.get("id") == aid:
            return a
    return None


def settings():
    return load_all()["settings"]


def save_settings(patch):
    with _lock, _util.FileLock(_p("accounts.lock")):
        d = load_all()
        d["settings"].update(patch)
        _save_all(d)
        return d["settings"]


def new_id():
    have = {a["id"] for a in accounts()}
    while True:
        i = "a" + _secrets.token_hex(4)
        if i not in have:
            return i


def put_account(acct):
    """新建或整条替换（按 id）。返回保存后的账号。"""
    with _lock, _util.FileLock(_p("accounts.lock")):
        d = load_all()
        rows = [a for a in d["accounts"] if a["id"] != acct["id"]]
        if len(rows) >= ACCOUNTS_MAX and len(rows) == len(d["accounts"]):
            raise ValueError("最多添加 %d 个邮箱账号" % ACCOUNTS_MAX)
        found = False
        for i, a in enumerate(d["accounts"]):
            if a["id"] == acct["id"]:
                d["accounts"][i] = acct
                found = True
        if not found:
            d["accounts"].append(acct)
        _save_all(d)
    return acct


def drop_account(aid):
    with _lock, _util.FileLock(_p("accounts.lock")):
        d = load_all()
        n = len(d["accounts"])
        d["accounts"] = [a for a in d["accounts"] if a["id"] != aid]
        if len(d["accounts"]) == n:
            return False
        _save_all(d)
    set_secret(aid, None)
    purge_account_cache(aid)
    return True


# ---------------------------------------------------------------- 密钥（单独文件，0600，不回传）
def _secrets_all():
    return _read_json(_p("secrets.json"), {})


def get_secret(aid):
    """应用专用密码 / 授权码 / 密码（Google 登录的账号没有，返回 ""）。"""
    v = _secrets_all().get(aid)
    if isinstance(v, dict) and isinstance(v.get("password"), str):
        return v["password"]
    return ""


def get_oauth(aid):
    """Google 登录账号的 {"refresh_token", "scope"}；没有返回 {}。"""
    v = _secrets_all().get(aid)
    o = v.get("oauth") if isinstance(v, dict) else None
    return dict(o) if isinstance(o, dict) and isinstance(o.get("refresh_token"), str) else {}


def has_secret(aid):
    return bool(get_secret(aid)) or bool(get_oauth(aid).get("refresh_token"))


def _write_secrets(d):
    _util.atomic_write_json(_p("secrets.json"), d, mode=0o600)
    try:
        os.chmod(_p("secrets.json"), 0o600)
    except OSError:
        pass


def set_secret(aid, password):
    """password=None 删掉（连同 Google 令牌）。存密码会替换掉这个账号原来的 Google 令牌。"""
    with _lock, _util.FileLock(_p("secrets.lock")):
        ensure_dir()
        d = _secrets_all()
        if password is None:
            if aid not in d:
                return
            d.pop(aid, None)
        else:
            d[aid] = {"password": str(password)[:PASSWORD_MAX], "at": int(time.time())}
        _write_secrets(d)


def set_oauth(aid, oauth):
    """存 Google 登录的 refresh token（替换掉这个账号原来的密码）。oauth=None 删掉。"""
    with _lock, _util.FileLock(_p("secrets.lock")):
        ensure_dir()
        d = _secrets_all()
        if oauth is None:
            if aid not in d:
                return
            d.pop(aid, None)
        else:
            d[aid] = {"oauth": {"refresh_token": str(oauth.get("refresh_token") or "")[:2048],
                                "scope": str(oauth.get("scope") or "")[:300]}, "at": int(time.time())}
        _write_secrets(d)


def raw_secret(key):
    """非账号的密钥项（如 "_google" 客户端密钥）。"""
    v = _secrets_all().get(key)
    return v if isinstance(v, dict) else {}


def put_raw_secret(key, value):
    with _lock, _util.FileLock(_p("secrets.lock")):
        ensure_dir()
        d = _secrets_all()
        if value is None:
            if key not in d:
                return
            d.pop(key, None)
        else:
            d[key] = dict(value, at=int(time.time()))
        _write_secrets(d)


# ---------------------------------------------------------------- sqlite 缓存
SCHEMA = """
CREATE TABLE IF NOT EXISTS msgs(
  id TEXT PRIMARY KEY, account TEXT NOT NULL, skey TEXT NOT NULL, date INTEGER NOT NULL,
  from_name TEXT, from_addr TEXT, to_addr TEXT, cc TEXT, subject TEXT, snippet TEXT,
  unread INTEGER NOT NULL DEFAULT 0, local_read INTEGER NOT NULL DEFAULT 0, has_att INTEGER NOT NULL DEFAULT 0,
  size INTEGER NOT NULL DEFAULT 0, text TEXT, html TEXT, atts TEXT, body_state TEXT, msgid TEXT,
  added INTEGER NOT NULL, bytes INTEGER NOT NULL DEFAULT 0, UNIQUE(account, skey));
CREATE INDEX IF NOT EXISTS msgs_acct_date ON msgs(account, date DESC);
CREATE INDEX IF NOT EXISTS msgs_date ON msgs(date DESC);
CREATE TABLE IF NOT EXISTS inline_img(msg TEXT NOT NULL, cid TEXT NOT NULL, mime TEXT, data BLOB, PRIMARY KEY(msg, cid));
CREATE TABLE IF NOT EXISTS acct_state(account TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS handoff(msg TEXT NOT NULL, conv TEXT NOT NULL, at INTEGER NOT NULL, PRIMARY KEY(msg, conv));
CREATE TABLE IF NOT EXISTS trashed(id TEXT PRIMARY KEY, account TEXT NOT NULL, at INTEGER NOT NULL, status TEXT NOT NULL,
  row TEXT, info TEXT);
"""
TRASH_KEEP = 7 * 86400     # 移到垃圾箱后多久内能撤销（同 Agent 操作记录的 7 天）；过了清掉缓存行（服务器上的信还在垃圾箱）
SUMMARY_COLS = ("id", "account", "date", "from_name", "from_addr", "to_addr", "cc", "subject", "snippet", "unread",
                "local_read", "has_att", "size", "body_state")


def db():
    """进程内一个连接（check_same_thread=False，所有访问拿 _db_lock）。ROOT 变了就重开（测试）。"""
    path = _p("cache.sqlite3")
    with _db_lock:
        if _db["conn"] is not None and _db["path"] == path and os.path.exists(path):
            return _db["conn"]
        if _db["conn"] is not None:
            try:
                _db["conn"].close()
            except Exception:
                pass
        ensure_dir()
        try:
            conn = _open(path)
        except sqlite3.DatabaseError as e:
            # 缓存坏了：改名留着，新建一个空的（邮件会重新同步；游标也在里面，所以会重新回填，不发事件）
            print("[mail] 邮件缓存打不开（%r），已改名备份后重建" % (e,), flush=True)
            for suf in ("", "-wal", "-shm"):
                try:
                    os.replace(path + suf, "%s%s.bad-%d" % (path, suf, int(time.time())))
                except OSError:
                    pass
            conn = _open(path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _db.update(path=path, conn=conn)
        return conn


def _open(path):
    new = not os.path.exists(path)
    conn = sqlite3.connect(path, timeout=15, check_same_thread=False, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        if new:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            pass
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(SCHEMA)
        conn.execute("SELECT COUNT(*) FROM msgs").fetchone()
    except BaseException:
        conn.close()
        raise
    return conn


def reset_db():
    """测试用 / 缓存坏了时：关掉连接（下次 db() 重开）。"""
    with _db_lock:
        if _db["conn"] is not None:
            try:
                _db["conn"].close()
            except Exception:
                pass
        _db.update(path=None, conn=None)


def q(sql, args=()):
    with _db_lock:
        return db().execute(sql, args).fetchall()


def msg_id(account_id, skey):
    import hashlib
    return "m" + hashlib.sha1(("%s|%s" % (account_id, skey)).encode("utf-8")).hexdigest()[:23]


def get_state(aid):
    rows = q("SELECT data FROM acct_state WHERE account=?", (aid,))
    if not rows:
        return {}
    try:
        d = json.loads(rows[0]["data"])
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def put_state(aid, d):
    with _db_lock:
        db().execute("INSERT OR REPLACE INTO acct_state(account, data) VALUES(?, ?)",
                     (aid, json.dumps(d, ensure_ascii=False)[:200000]))


def known_keys(aid):
    return [r["skey"] for r in q("SELECT skey FROM msgs WHERE account=?", (aid,))]


def _bytes_of(m):
    return sum(len(str(m.get(k) or "")) for k in ("subject", "snippet", "text", "html", "to", "cc")) + \
        sum(len(v[1]) for v in (m.get("inline") or {}).values())


def apply_sync(aid, res, exists):
    """把一次同步结果写进缓存（一个事务）。exists() 在事务里再确认账号还在（同步期间被删了就什么也不写）。
    返回新写入的邮件 id 列表（按日期新的在前）。"""
    now = int(time.time())
    added = []
    with _db_lock:
        c = db()
        c.execute("BEGIN IMMEDIATE")
        try:
            if not exists():
                c.execute("ROLLBACK")
                return []
            if res.reset:
                _purge(c, aid)
            for m in res.messages:
                key = str(m.get("key") or "")
                if not key:
                    continue
                mid = msg_id(aid, key)
                # 撤销「移到垃圾箱」时放回的行保留原 id、换了新 skey（2026-12-03），按 (账号, skey) 也算已有
                if c.execute("SELECT 1 FROM msgs WHERE id=? OR (account=? AND skey=?)", (mid, aid, key)).fetchone():
                    continue
                c.execute("INSERT INTO msgs(id, account, skey, date, from_name, from_addr, to_addr, cc, subject, snippet, "
                          "unread, local_read, has_att, size, text, html, atts, body_state, msgid, added, bytes) "
                          "VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?,?,?,?,?,?)",
                          (mid, aid, key, int(m.get("date") or now), m.get("from_name") or "", m.get("from_addr") or "",
                           m.get("to") or "", m.get("cc") or "", m.get("subject") or "", m.get("snippet") or "",
                           1 if m.get("unread") else 0, 1 if m.get("has_att") else 0, int(m.get("size") or 0),
                           m.get("text") or "", m.get("html") or "", json.dumps(m.get("atts") or [], ensure_ascii=False),
                           m.get("body_state") or "full", m.get("msgid") or "", now, _bytes_of(m)))
                for cid, (mime, data) in (m.get("inline") or {}).items():
                    c.execute("INSERT OR REPLACE INTO inline_img(msg, cid, mime, data) VALUES(?,?,?,?)",
                              (mid, cid[:200], mime, sqlite3.Binary(data)))
                added.append((int(m.get("date") or now), mid))
            flips = 0
            for key, unread in (res.unread or {}).items():
                flips += c.execute("UPDATE msgs SET unread=? WHERE account=? AND skey=? AND unread<>?",
                                   (1 if unread else 0, aid, str(key), 1 if unread else 0)).rowcount
            if res.present is not None:
                have = c.execute("SELECT id, skey FROM msgs WHERE account=?", (aid,)).fetchall()
                new_keys = {str(m.get("key")) for m in res.messages}
                for r in have:
                    if r["skey"] not in res.present and r["skey"] not in new_keys:
                        _del_msg(c, r["id"])
                        flips += 1
            c.execute("INSERT OR REPLACE INTO acct_state(account, data) VALUES(?, ?)",
                      (aid, json.dumps(res.state or {}, ensure_ascii=False)))
            c.execute("COMMIT")
        except BaseException:
            try:
                c.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    if added or flips or res.reset:   # 新邮件 / 服务器上已读或删了：开着的收件箱、首页卡片跟着变（2026-12-02）
        _changes.bump("mail", aid)
    added.sort(reverse=True)
    return [mid for _, mid in added]


def _del_msg(c, mid):
    c.execute("DELETE FROM msgs WHERE id=?", (mid,))
    c.execute("DELETE FROM inline_img WHERE msg=?", (mid,))
    c.execute("DELETE FROM handoff WHERE msg=?", (mid,))


def _purge(c, aid):
    ids = [r["id"] for r in c.execute("SELECT id FROM msgs WHERE account=?", (aid,)).fetchall()]
    ids += [r["id"] for r in c.execute("SELECT id FROM trashed WHERE account=?", (aid,)).fetchall()]
    c.execute("DELETE FROM trashed WHERE account=?", (aid,))
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        marks = ",".join("?" * len(part))
        c.execute("DELETE FROM inline_img WHERE msg IN (%s)" % marks, part)
        c.execute("DELETE FROM handoff WHERE msg IN (%s)" % marks, part)
    c.execute("DELETE FROM msgs WHERE account=?", (aid,))


def purge_account_cache(aid):
    """删账号时：清掉它的全部缓存和同步游标。"""
    with _db_lock:
        c = db()
        c.execute("BEGIN IMMEDIATE")
        try:
            _purge(c, aid)
            c.execute("DELETE FROM acct_state WHERE account=?", (aid,))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        try:
            c.execute("PRAGMA incremental_vacuum")
        except sqlite3.Error:
            pass


def prune(aid, keep):
    """每个账号最多留 keep 封（旧的先删）。"""
    with _db_lock:
        c = db()
        rows = c.execute("SELECT id FROM msgs WHERE account=? ORDER BY date DESC, id DESC LIMIT -1 OFFSET ?",
                         (aid, int(keep))).fetchall()
        if not rows:
            return 0
        c.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                _del_msg(c, r["id"])
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        return len(rows)


def prune_total(max_bytes, keep_min=20):
    """缓存总量（按存的字数估）超过上限：从全局最旧的删起，每个账号至少留 keep_min 封。"""
    with _db_lock:
        c = db()
        total = c.execute("SELECT COALESCE(SUM(bytes), 0) FROM msgs").fetchone()[0]
        if total <= max_bytes:
            return 0
        rows = c.execute("SELECT id, account, bytes FROM msgs ORDER BY date ASC, id ASC").fetchall()
        per = {}
        for r in c.execute("SELECT account, COUNT(*) n FROM msgs GROUP BY account").fetchall():
            per[r["account"]] = r["n"]
        n = 0
        c.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                if total <= max_bytes * 0.9:
                    break
                if per.get(r["account"], 0) <= keep_min:
                    continue
                _del_msg(c, r["id"])
                per[r["account"]] -= 1
                total -= int(r["bytes"] or 0)
                n += 1
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
        try:
            c.execute("PRAGMA incremental_vacuum")
        except sqlite3.Error:
            pass
        return n


def get_msg(mid):
    if not MSG_ID_RE.match(str(mid or "")):
        return None
    rows = q("SELECT * FROM msgs WHERE id=?", (mid,))
    if not rows:
        return None
    d = dict(rows[0])
    try:
        d["atts"] = json.loads(d.get("atts") or "[]")
    except ValueError:
        d["atts"] = []
    return d


def inline_of(mid):
    return {r["cid"]: (r["mime"], bytes(r["data"])) for r in q("SELECT cid, mime, data FROM inline_img WHERE msg=?", (mid,))}


def update_body(mid, m):
    """lazy 邮件打开时取到了正文：补上。"""
    with _db_lock:
        c = db()
        c.execute("BEGIN IMMEDIATE")
        try:
            c.execute("UPDATE msgs SET text=?, html=?, atts=?, body_state=?, snippet=?, has_att=?, bytes=? WHERE id=?",
                      (m.get("text") or "", m.get("html") or "", json.dumps(m.get("atts") or [], ensure_ascii=False),
                       m.get("body_state") or "full", m.get("snippet") or "", 1 if m.get("has_att") else 0,
                       _bytes_of(m), mid))
            for cid, (mime, data) in (m.get("inline") or {}).items():
                c.execute("INSERT OR REPLACE INTO inline_img(msg, cid, mime, data) VALUES(?,?,?,?)",
                          (mid, cid[:200], mime, sqlite3.Binary(data)))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def set_read(ids, read):
    n = 0
    with _db_lock:
        c = db()
        for mid in ids:
            if MSG_ID_RE.match(str(mid or "")):
                if read:
                    cur = c.execute("UPDATE msgs SET local_read=1 WHERE id=?", (mid,))
                else:   # 标为未读：本地标记清掉，服务器已读的也当未读显示
                    cur = c.execute("UPDATE msgs SET local_read=0, unread=1 WHERE id=?", (mid,))
                n += cur.rowcount
    return n


def is_unread(row):
    return bool(row["unread"]) and not bool(row["local_read"])


def list_msgs(accounts_on, account="", unread=False, q_words=None, before=None, limit=50, scan_max=5000, to_addr=""):
    """统一收件箱：accounts_on = 启用 / 存在的账号 id 列表（停用的账号也显示其缓存，由调用方决定传哪些）。
    before = (date, id) 游标。q_words 已 casefold 的关键词（都要有）。to_addr（2026-12-03，cloud-mail 按收件地址筛）：
    已规整成小写的单个地址，收件人字段等于它（不分大小写）的才要。返回 (rows, more)。"""
    ids = [a for a in accounts_on if not account or a == account]
    if not ids:
        return [], False
    marks = ",".join("?" * len(ids))
    sql = "SELECT %s FROM msgs WHERE account IN (%s)" % (", ".join(SUMMARY_COLS), marks)
    args = list(ids)
    if unread:
        sql += " AND unread=1 AND local_read=0"
    if to_addr:
        sql += " AND lower(trim(to_addr))=?"
        args.append(str(to_addr).strip().lower())
    if before:
        sql += " AND (date < ? OR (date = ? AND id < ?))"
        args += [int(before[0]), int(before[0]), before[1]]
    if q_words:
        # 先用第一个词在 SQL 里粗筛（ASCII 大小写不敏感），再在 Python 里按全部关键词 casefold 精确核对
        w = q_words[0].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        sql += (" AND (subject LIKE ? ESCAPE '\\' OR from_name LIKE ? ESCAPE '\\' OR from_addr LIKE ? ESCAPE '\\'"
                " OR snippet LIKE ? ESCAPE '\\' OR to_addr LIKE ? ESCAPE '\\')")
        args += ["%" + w + "%"] * 5
        sql += " ORDER BY date DESC, id DESC LIMIT ?"
        args.append(scan_max)
    else:
        sql += " ORDER BY date DESC, id DESC LIMIT ?"
        args.append(limit + 1)
    rows = [dict(r) for r in q(sql, args)]
    if q_words:
        def hay(r):
            return "\n".join(str(r.get(k) or "") for k in ("subject", "from_name", "from_addr", "snippet", "to_addr")).casefold()
        rows = [r for r in rows if all(w in hay(r) for w in q_words)]
    more = len(rows) > limit
    return rows[:limit], more


def counts():
    """{账号 id: {"total", "unread"}}"""
    out = {}
    for r in q("SELECT account, COUNT(*) n, SUM(CASE WHEN unread=1 AND local_read=0 THEN 1 ELSE 0 END) u "
               "FROM msgs GROUP BY account"):
        out[r["account"]] = {"total": int(r["n"] or 0), "unread": int(r["u"] or 0)}
    return out


def addr_counts(aid, limit=50):
    """一个账号缓存里按收件地址分的封数 / 未读（cloud-mail「所有地址」筛选 chip 用）：[{addr, n, unread}]，封数多的在前。"""
    out = []
    for r in q("SELECT lower(trim(to_addr)) a, COUNT(*) n, SUM(CASE WHEN unread=1 AND local_read=0 THEN 1 ELSE 0 END) u "
               "FROM msgs WHERE account=? AND to_addr<>'' GROUP BY lower(trim(to_addr)) ORDER BY n DESC, a LIMIT ?",
               (aid, int(limit))):
        out.append({"addr": str(r["a"] or "")[:254], "n": int(r["n"] or 0), "unread": int(r["u"] or 0)})
    return out


def cache_bytes():
    rows = q("SELECT COALESCE(SUM(bytes), 0) b FROM msgs")
    return int(rows[0]["b"] or 0) if rows else 0


def grant_handoff(mid, conv):
    with _db_lock:
        db().execute("INSERT OR REPLACE INTO handoff(msg, conv, at) VALUES(?,?,?)", (mid, conv[:80], int(time.time())))


def handoff_convs(mid):
    return [r["conv"] for r in q("SELECT conv FROM handoff WHERE msg=? ORDER BY at DESC", (mid,))]


def audit(caller, cap, ids):
    _util.append_log(_p("access.log"), "%s %s %s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(caller)[:80], cap,
                                                        ",".join(str(i) for i in (ids or [])[:50]) or "-"))


from wbcore.config import state_path  # noqa: E402


# ---------------------------------------------------------------- 移到垃圾箱（2026-12-03，packs/mail/trash.py）
# 移到服务器垃圾箱后，本地缓存行挪进 trashed 表（收件箱、未读数、首页卡片就看不到了），内联图和「交给 Agent」记录留着；
# 撤销时原样放回（保留原来的邮件 id，skey 换成移回收件箱后的新 UID），所以链接、操作记录、草稿的 reply_to 都还对得上。
TRASH_COLS = ("id", "account", "skey", "date", "from_name", "from_addr", "to_addr", "cc", "subject", "snippet", "unread",
              "local_read", "has_att", "size", "text", "html", "atts", "body_state", "msgid", "added", "bytes")


def trash_local(mid, info, at):
    """把缓存行挪进 trashed（info = 撤销要的服务器信息）。行不在了返回 False。"""
    with _db_lock:
        c = db()
        c.execute("BEGIN IMMEDIATE")
        try:
            r = c.execute("SELECT * FROM msgs WHERE id=?", (mid,)).fetchone()
            if not r:
                c.execute("ROLLBACK")
                return False
            row = {k: r[k] for k in TRASH_COLS}
            c.execute("INSERT OR REPLACE INTO trashed(id, account, at, status, row, info) VALUES(?,?,?,?,?,?)",
                      (mid, r["account"], int(at), "trashed", json.dumps(row, ensure_ascii=False),
                       json.dumps(info or {}, ensure_ascii=False)))
            c.execute("DELETE FROM msgs WHERE id=?", (mid,))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return True


def drop_local(mid):
    """永久删除（cloud-mail）/ 服务器上已经没有了：缓存行、内联图、交给 Agent 记录一起删。"""
    with _db_lock:
        c = db()
        c.execute("BEGIN IMMEDIATE")
        try:
            _del_msg(c, mid)
            c.execute("DELETE FROM trashed WHERE id=?", (mid,))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise


def trashed_get(mid):
    """-> {id, account, at, status: trashed|restored, row, info} 或 None。"""
    if not MSG_ID_RE.match(str(mid or "")):
        return None
    rows = q("SELECT * FROM trashed WHERE id=?", (mid,))
    if not rows:
        return None
    d = dict(rows[0])
    for k in ("row", "info"):
        try:
            d[k] = json.loads(d.get(k) or "null")
        except ValueError:
            d[k] = None
    return d


def restore_local(mid, new_skey):
    """撤销：把行放回 msgs（原 id，skey 换成 new_skey）。new_skey 空 = 不知道新 UID，不放回（下一轮同步会当新邮件拉回来），
    内联图和交给 Agent 记录这时也清掉。-> True = 放回了。"""
    with _db_lock:
        c = db()
        c.execute("BEGIN IMMEDIATE")
        try:
            t = c.execute("SELECT * FROM trashed WHERE id=?", (mid,)).fetchone()
            put = False
            if t and t["status"] == "trashed":
                try:
                    row = json.loads(t["row"] or "null")
                except ValueError:
                    row = None
                if new_skey and isinstance(row, dict):
                    clash = c.execute("SELECT 1 FROM msgs WHERE id=? OR (account=? AND skey=?)",
                                      (mid, row.get("account"), new_skey)).fetchone()
                    if not clash:
                        row = dict(row, id=mid, skey=str(new_skey))
                        c.execute("INSERT INTO msgs(%s) VALUES(%s)" % (",".join(TRASH_COLS), ",".join("?" * len(TRASH_COLS))),
                                  [row.get(k) if k not in ("unread", "local_read", "has_att", "size", "added", "bytes", "date")
                                   else int(row.get(k) or 0) for k in TRASH_COLS])
                        put = True
                if not put:
                    c.execute("DELETE FROM inline_img WHERE msg=?", (mid,))
                    c.execute("DELETE FROM handoff WHERE msg=?", (mid,))
                c.execute("UPDATE trashed SET status='restored', row=NULL WHERE id=?", (mid,))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return put


def sweep_trashed(now=None):
    """清掉超过 TRASH_KEEP 的删除记录（连同还没撤销的那封的内联图、交给 Agent 记录）。-> 清掉几条。"""
    cut = int(now if now is not None else time.time()) - TRASH_KEEP
    with _db_lock:
        c = db()
        rows = c.execute("SELECT id, status FROM trashed WHERE at<?", (cut,)).fetchall()
        if not rows:
            return 0
        c.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                if r["status"] == "trashed" and not c.execute("SELECT 1 FROM msgs WHERE id=?", (r["id"],)).fetchone():
                    c.execute("DELETE FROM inline_img WHERE msg=?", (r["id"],))
                    c.execute("DELETE FROM handoff WHERE msg=?", (r["id"],))
                c.execute("DELETE FROM trashed WHERE id=?", (r["id"],))
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    return len(rows)
