"""邮箱的回信草稿（2026-12-02）：先草稿、后确认发送。

设计约定：Agent 只能写草稿，用户确认后才发出。
- 存储：data/mail/drafts.json（本包自己的数据目录，0600，进程锁 + drafts.lock 文件锁 + 原子写；坏了改名 .bad-<时间> 当空的；
  进备份「插件」类）。缓存库 cache.sqlite3 坏了会重建，所以草稿不放那里。
- 一条草稿：id、account（发件账号 id）、to / cc（[{name, addr}]）、subject、text（纯文本正文）、
  reply_to（回复的是缓存里哪封邮件的 id）、reply_key（那封在来源里的键，cloud-mail 回复要用）、in_reply_to / references
  （原信 Message-ID）、send_from（2026-12-03：回信 / 转发时 = 原邮件收件地址，只有 cloud-mail 发信用，且要在登录用户名下）、
  source（user / agent）、by（user / agent:<编号> / plugin:<id> / pack:<id>）、by_name、
  status（draft / sending / sent / failed）、error、created / updated / sent_at、rev（每改一次 +1，发送确认绑定它）。
- 上限：最多 DRAFTS_MAX 条（已发送的超过 SENT_KEEP 条从最旧的删起，满了新建返回 409）；主题 ≤ SUBJECT_MAX 字、
  正文 ≤ TEXT_MAX 字、收件人 + 抄送各 ≤ RCPT_MAX 个；每个 Agent / 插件每天最多建 DAILY_MAX 条（429）。
- 状态：只有本模块的 mark_* 能改 status；能力（Agent / 插件）只能写 draft 状态的内容字段，永远碰不到发送。
- 附件（2026-12-02 第二版，attach.py）：atts 列表（上传的 / 从快传选的 kind=file，原信附件 kind=orig），加减附件和改内容一样
  rev +1（已拿到的发送确认码随之作废）；删草稿、发送成功时删掉它的附件文件（调用方用 attach.remove_files）。
- 转发：fwd_of（转发的缓存邮件 id）、fwd_subject；主题加「Fwd: 」，正文带原信头部和原文。
"""
import copy
import os
import re
import secrets as _secrets
import threading
import time

from wbcore import util as _util
from packs.mail import store

DRAFTS_MAX = 200
SENT_KEEP = 50
SUBJECT_MAX = 300
TEXT_MAX = 16000           # 浏览器请求体上限是 64KB（内核），中文 3 字节 / 字，16000 字留足余量
QUOTE_MAX = 4000           # 回复时引用原信最多几个字
RCPT_MAX = 20
DAILY_MAX = 30             # 每个 Agent / 插件每天最多建几条
SENDING_STALE = 300        # 「发送中」超过 5 分钟（进程中途退出）当失败
ID_RE = re.compile(r"d[0-9a-f]{12}\Z")
STATUSES = ("draft", "sending", "sent", "failed")
RE_PREFIX = re.compile(r"^\s*(re|回复|答复|回覆)\s*[:：]", re.I)
FWD_PREFIX = re.compile(r"^\s*(fwd?|转发|轉寄)\s*[:：]", re.I)
FWD_TEXT_MAX = 12000       # 转发时正文里带原文最多几个字

_lock = threading.RLock()


class DraftError(Exception):
    def __init__(self, code, msg):
        Exception.__init__(self, msg)
        self.code = code
        self.msg = msg


def _path():
    return os.path.join(store.root(), "drafts.json")


def _load():
    d = store._read_json(_path(), {})
    rows = [x for x in (d.get("drafts") or []) if isinstance(x, dict) and ID_RE.match(str(x.get("id") or ""))]
    now = time.time()
    for x in rows:
        if x.get("status") not in STATUSES:
            x["status"] = "draft"
        if x.get("status") == "sending" and now - float(x.get("updated") or 0) > SENDING_STALE:
            x["status"] = "failed"
            x["error"] = "发送中途被打断，不确定有没有发出：请先到这个邮箱的「已发送」里核对，没有再重发"
    return rows


def _save(rows):
    store.ensure_dir()
    _util.atomic_write_json(_path(), {"version": 1, "drafts": rows}, mode=0o600, indent=1)
    try:
        os.chmod(_path(), 0o600)
    except OSError:
        pass


class _Tx(object):
    """with _Tx() as rows: 改 rows（原地）——进程锁 + 文件锁里读、改、写。"""

    def __enter__(self):
        _lock.acquire()
        self.fl = _util.FileLock(os.path.join(store.root(), "drafts.lock"))
        self.fl.__enter__()
        self.rows = _load()
        return self.rows

    def __exit__(self, et, ev, tb):
        try:
            if et is None:
                _save(self.rows)
        finally:
            self.fl.__exit__(et, ev, tb)
            _lock.release()


def all_drafts():
    with _lock:
        return _load()


def get(did):
    if not ID_RE.match(str(did or "")):
        return None
    for x in all_drafts():
        if x["id"] == did:
            return x
    return None


def counts():
    c = {"draft": 0, "agent_pending": 0, "sent": 0, "failed": 0, "sending": 0, "total": 0}
    for x in all_drafts():
        c["total"] += 1
        c[x["status"]] = c.get(x["status"], 0) + 1
        if x["status"] in ("draft", "failed") and x.get("source") == "agent":
            c["agent_pending"] += 1
    return c


# ---------------------------------------------------------------- 字段
def clean_text(v, n):
    s = "" if v is None else v
    if not isinstance(s, str):
        raise DraftError(400, "内容要是文字")
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    if len(s) > n:
        raise DraftError(413, "太长了：最多 %d 字（现在 %d 字）" % (n, len(s)))
    return s


def clean_subject(v):
    s = clean_text(v, SUBJECT_MAX * 4)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > SUBJECT_MAX:
        raise DraftError(413, "主题太长：最多 %d 字" % SUBJECT_MAX)
    return s


def clean_rcpts(v, label):
    try:
        pairs = _util.parse_addr_list(v, RCPT_MAX)
    except ValueError as e:
        raise DraftError(400, "%s：%s" % (label, e))
    return [{"name": n, "addr": a} for n, a in pairs]


def fmt_rcpts(rows):
    """给人看 / 回填输入框的「张三 <a@b.cn>, c@d.cn」（不做 RFC 2047 编码；名字里有逗号等就加引号，parse_addr_list 能原样解析回来）。"""
    out = []
    for r in rows or []:
        name, addr = r.get("name") or "", r.get("addr") or ""
        if not name:
            out.append(addr)
        elif re.search(r'[,;:<>()\[\]@"\\]', name):
            out.append('"%s" <%s>' % (name.replace("\\", "").replace('"', ""), addr))
        else:
            out.append("%s <%s>" % (name, addr))
    return ", ".join(out)


def _msgid(v):
    v = str(v or "").strip()
    m = re.search(r"<[^<>\s]{1,250}>", v)
    if m:
        return m.group(0)
    if v and re.fullmatch(r"[^<>\s]{1,250}@[^<>\s]{1,250}", v):
        return "<%s>" % v
    return ""


def re_subject(subj):
    s = re.sub(r"\s+", " ", str(subj or "")).strip()
    if RE_PREFIX.match(s):
        return s[:SUBJECT_MAX]
    return ("Re: " + (s or "（无主题）"))[:SUBJECT_MAX]


def quote_block(m, when_text):
    """原信引用：「在 2026-12-01 09:30，张三 <zhangsan@example.com> 写道：」+ 每行加「> 」，最多 QUOTE_MAX 字。"""
    who = m.get("from_name") or ""
    addr = m.get("from_addr") or ""
    who = ("%s <%s>" % (who, addr)) if who and addr else (who or addr or "对方")
    body = (m.get("text") or m.get("snippet") or "").replace("\r\n", "\n").strip()
    cut = len(body) > QUOTE_MAX
    body = body[:QUOTE_MAX]
    lines = ["> " + ln if ln.strip() else ">" for ln in body.split("\n")]
    if cut:
        lines.append("> …（原信较长，后面省略）")
    return "在 %s，%s 写道：\n%s" % (when_text or "", who, "\n".join(lines))


def reply_seed(m, acct, when_text):
    """回复一封缓存里的邮件：收件人 = 原发件人，主题加 Re:，In-Reply-To / References = 原 Message-ID，正文带引用。"""
    to = []
    if m.get("from_addr"):
        try:
            to = clean_rcpts([m["from_addr"]], "收件人")
            to[0]["name"] = re.sub(r"[\x00-\x1f\x7f<>\"]", "", m.get("from_name") or "").strip()[:80]
        except DraftError:
            to = []
    mid = _msgid(m.get("msgid"))
    return {"account": m.get("account") or "", "to": to, "cc": [], "subject": re_subject(m.get("subject")),
            "reply_to": m["id"], "reply_key": str(m.get("skey") or "")[:80], "reply_subject": (m.get("subject") or "")[:200],
            "in_reply_to": mid, "references": mid, "quote": quote_block(m, when_text), "send_from": _orig_rcpt(m)}


def _orig_rcpt(m):
    """回信 / 转发默认的发件地址 = 原邮件的收件地址（2026-12-03；只有 cloud-mail 发信用它，且要在登录用户名下）。"""
    from packs.mail.sources.cloudmail import bare_addr
    return bare_addr(m.get("to_addr") or m.get("to"))


def fwd_subject(subj):
    s = re.sub(r"\s+", " ", str(subj or "")).strip()
    if FWD_PREFIX.match(s):
        return s[:SUBJECT_MAX]
    return ("Fwd: " + (s or "（无主题）"))[:SUBJECT_MAX]


def forward_block(m, when_text):
    """转发的正文：「---------- 转发的邮件 ----------」+ 原信头部（发件人、日期、主题、收件人、抄送）+ 原文（最多 FWD_TEXT_MAX 字）。"""
    who = m.get("from_name") or ""
    addr = m.get("from_addr") or ""
    who = ("%s <%s>" % (who, addr)) if who and addr else (who or addr or "（未知）")
    body = (m.get("text") or m.get("snippet") or "").replace("\r\n", "\n").strip()
    cut = len(body) > FWD_TEXT_MAX
    lines = ["---------- 转发的邮件 ----------", "发件人：%s" % who, "日期：%s" % (when_text or ""),
             "主题：%s" % (m.get("subject") or "（无主题）")]
    if m.get("to_addr") or m.get("to"):
        lines.append("收件人：%s" % (m.get("to_addr") or m.get("to"))[:500])
    if m.get("cc"):
        lines.append("抄送：%s" % m["cc"][:500])
    return "\n".join(lines) + "\n\n" + body[:FWD_TEXT_MAX] + ("\n…（原信较长，后面省略）" if cut else "")


def forward_seed(m, when_text):
    """转发一封缓存里的邮件：收件人空着，主题加 Fwd:，正文带原信头部；不带 In-Reply-To。"""
    return {"account": m.get("account") or "", "to": [], "cc": [], "subject": fwd_subject(m.get("subject")),
            "fwd_of": m["id"], "fwd_subject": (m.get("subject") or "")[:200], "body": forward_block(m, when_text),
            "send_from": _orig_rcpt(m)}


def _clean_from(v):
    from packs.mail.sources.cloudmail import bare_addr
    return bare_addr(v)


def _new_id(rows):
    have = {x["id"] for x in rows}
    while True:
        i = "d" + _secrets.token_hex(6)
        if i not in have:
            return i


def _prune_sent(rows):
    sent = sorted([x for x in rows if x["status"] == "sent"], key=lambda x: x.get("sent_at") or x.get("updated") or 0)
    drop = {x["id"] for x in sent[:max(0, len(sent) - SENT_KEEP)]}
    if len(rows) - len(drop) >= DRAFTS_MAX:   # 还是满：已发送的再多删一些（最少留 10 条）
        for x in sent:
            if len(rows) - len(drop) < DRAFTS_MAX or len(sent) - len(drop) <= 10:
                break
            drop.add(x["id"])
    rows[:] = [x for x in rows if x["id"] not in drop]


def create(fields, source, by, by_name=""):
    """fields：account、to、cc、subject、text 已经清洗过；reply_* 来自 reply_seed。返回新草稿。"""
    now = int(time.time())
    with _Tx() as rows:
        _prune_sent(rows)
        if len(rows) >= DRAFTS_MAX:
            raise DraftError(409, "草稿已经有 %d 条（上限）：请先在邮箱「草稿」里删掉一些" % DRAFTS_MAX)
        if source != "user":
            day = time.strftime("%Y-%m-%d", time.localtime(now))
            n = sum(1 for x in rows if x.get("by") == by and time.strftime("%Y-%m-%d", time.localtime(x.get("created") or 0)) == day)
            if n >= DAILY_MAX:
                raise DraftError(429, "今天已经建了 %d 条草稿（每天上限 %d），明天再建或请用户自己写" % (n, DAILY_MAX))
        d = {"id": _new_id(rows), "account": fields.get("account") or "", "to": fields.get("to") or [],
             "cc": fields.get("cc") or [], "subject": fields.get("subject") or "", "text": fields.get("text") or "",
             "reply_to": fields.get("reply_to") or "", "reply_key": fields.get("reply_key") or "",
             "reply_subject": fields.get("reply_subject") or "", "in_reply_to": fields.get("in_reply_to") or "",
             "references": fields.get("references") or "", "fwd_of": fields.get("fwd_of") or "",
             "fwd_subject": fields.get("fwd_subject") or "", "atts": list(fields.get("atts") or []),
             "send_from": _clean_from(fields.get("send_from")),
             "source": "agent" if source != "user" else "user",
             "by": str(by or "user")[:80], "by_name": str(by_name or "")[:40], "status": "draft", "error": "",
             "created": now, "updated": now, "sent_at": 0, "rev": 1, "user_edited": False}
        rows.append(d)
        return dict(d)


def update(did, patch, who="user", snap=None):
    """改内容字段（to / cc / subject / text / account）。who="user" 用户；否则必须是建它的那个调用方。
    已发送 / 发送中的改不了（409）。失败的改了变回草稿。返回改后的草稿。
    snap（2026-12-02，可选 dict）：在同一把锁里把改之前的内容字段复制进去（Agent 操作记录的撤销留底）。"""
    with _Tx() as rows:
        d = next((x for x in rows if x["id"] == did), None)
        if not d:
            raise DraftError(404, "草稿不在了（可能已被删除）")
        if who != "user" and d.get("by") != who:
            raise DraftError(403, "只能改你自己建的草稿（这条是%s建的）" % ("用户" if d.get("source") == "user" else "别人"))
        if d["status"] in ("sending", "sent"):
            raise DraftError(409, "这封已经%s，不能再改" % ("在发送" if d["status"] == "sending" else "发出去了"))
        if isinstance(snap, dict):
            snap.update(copy.deepcopy({k: d.get(k) for k in UNDO_FIELDS + ("status", "error", "rev")}))
        changed = False
        if "atts" in patch:
            from packs.mail import attach
            keep = [a for a in d.get("atts") or [] if a.get("kind") == "file"]
            new = list(patch["atts"])
            attach.check_fit(new, text=patch.get("text", d.get("text")))
            if [a.get("id") for a in new] != [a.get("id") for a in d.get("atts") or []]:
                d["atts"] = new
                changed = True
            gone = [a for a in keep if a.get("id") not in {x.get("id") for x in new}]
            if gone:
                attach.remove_files(gone)
        for k in ("account", "to", "cc", "subject", "text"):
            if k in patch and patch[k] != d.get(k):
                d[k] = patch[k]
                changed = True
        if changed or d["status"] == "failed":
            d["rev"] = int(d.get("rev") or 1) + 1
            d["updated"] = int(time.time())
            if d["status"] == "failed":
                d["status"], d["error"] = "draft", ""
            if who == "user" and d.get("source") == "agent":
                d["user_edited"] = True
        return dict(d)


def delete(did):
    with _Tx() as rows:
        d = next((x for x in rows if x["id"] == did), None)
        if not d:
            raise DraftError(404, "草稿不在了")
        if d["status"] == "sending":
            raise DraftError(409, "正在发送，等发完再删")
        rows[:] = [x for x in rows if x["id"] != did]
    from packs.mail import attach
    attach.remove_files(d.get("atts"))
    return d


# ---- 撤销 Agent 建 / 改的草稿（2026-12-02，Agent 操作记录）：和别的草稿写操作同一个 _Tx ----
UNDO_FIELDS = ("account", "to", "cc", "subject", "text", "atts")


def _undo_target(rows, did, rev):
    d = next((x for x in rows if x["id"] == did), None)
    if not d:
        raise DraftError(410, "这封草稿已经不在了（可能你已经删了或发出后被清理了）")
    if d["status"] == "sent":
        raise DraftError(409, "这封已经发出去了，撤不回")
    if d["status"] == "sending":
        raise DraftError(409, "这封正在发送，撤不了")
    if int(d.get("rev") or 0) != int(rev):
        raise DraftError(409, "这封草稿你之后又改过，没有动它；需要的话去「草稿」里自己改或删")
    return d


def undo_create(did, rev):
    """删掉 Agent 建的草稿（版本号还是建完时的才删）。返回删掉的那条。"""
    with _Tx() as rows:
        d = _undo_target(rows, did, rev)
        rows[:] = [x for x in rows if x["id"] != did]
    from packs.mail import attach
    attach.remove_files(d.get("atts"))
    return d


def undo_update(did, rev, before):
    """把 Agent 改过的草稿恢复成改之前（before = update(snap=) 留的底）。Agent 这次新挂的附件文件删掉。rev +1（确认码作废）。"""
    if not isinstance(before, dict):
        raise DraftError(410, "留底找不到了，撤销不了")
    with _Tx() as rows:
        d = _undo_target(rows, did, rev)
        keep = {str(a.get("id")) for a in before.get("atts") or []}
        added = [a for a in d.get("atts") or [] if a.get("kind") == "file" and str(a.get("id")) not in keep]
        for k in UNDO_FIELDS:
            if k in before:
                d[k] = copy.deepcopy(before[k])
        if before.get("status") == "failed":
            d["status"], d["error"] = "failed", str(before.get("error") or "")[:300]
        d["rev"] = int(d.get("rev") or 1) + 1
        d["updated"] = int(time.time())
        out = dict(d)
    from packs.mail import attach
    attach.remove_files(added)
    return out


def drop_account(aid):
    """删账号：它没发出去的草稿留着（账号清空，用户可以换发件账号），已发送的记录删掉。"""
    with _Tx() as rows:
        keep = []
        for x in rows:
            if x.get("account") == aid:
                if x["status"] == "sent":
                    continue
                if x["status"] != "sending":
                    x["account"] = ""
            keep.append(x)
        rows[:] = keep


def add_atts(did, entries, who="user"):
    """加附件（上传 / 快传 / 原信）。只有 draft / failed 状态能加；Agent / 插件只能给自己建的加。rev +1。
    放不下 raise attach.AttError；草稿状态不对 raise DraftError。返回改后的草稿。"""
    from packs.mail import attach
    with _Tx() as rows:
        d = next((x for x in rows if x["id"] == did), None)
        if not d:
            raise DraftError(404, "草稿不在了（可能已被删除）")
        if who != "user" and d.get("by") != who:
            raise DraftError(403, "只能改你自己建的草稿")
        if d["status"] in ("sending", "sent"):
            raise DraftError(409, "这封已经%s，不能再加附件" % ("在发送" if d["status"] == "sending" else "发出去了"))
        cur = list(d.get("atts") or [])
        for e in entries:
            attach.check_fit(cur, int(e.get("size") or 0), 1, d.get("text"))
            cur.append(e)
        d["atts"] = cur
        d["rev"] = int(d.get("rev") or 1) + 1
        d["updated"] = int(time.time())
        if d["status"] == "failed":
            d["status"], d["error"] = "draft", ""
        if who == "user" and d.get("source") == "agent":
            d["user_edited"] = True
        return dict(d)


def remove_att(did, att_id, who="user"):
    """去掉一个附件（上传的顺便删文件）。rev +1。返回改后的草稿。"""
    from packs.mail import attach
    with _Tx() as rows:
        d = next((x for x in rows if x["id"] == did), None)
        if not d:
            raise DraftError(404, "草稿不在了（可能已被删除）")
        if who != "user" and d.get("by") != who:
            raise DraftError(403, "只能改你自己建的草稿")
        if d["status"] in ("sending", "sent"):
            raise DraftError(409, "这封已经%s，不能再改附件" % ("在发送" if d["status"] == "sending" else "发出去了"))
        hit = [a for a in d.get("atts") or [] if a.get("id") == att_id]
        if not hit:
            raise DraftError(404, "这个附件已经不在草稿里了")
        d["atts"] = [a for a in d.get("atts") or [] if a.get("id") != att_id]
        d["rev"] = int(d.get("rev") or 1) + 1
        d["updated"] = int(time.time())
        if d["status"] == "failed":
            d["status"], d["error"] = "draft", ""
        if who == "user" and d.get("source") == "agent":
            d["user_edited"] = True
        out = dict(d)
    attach.remove_files(hit)
    return out


def referenced_files():
    """还没发出的草稿引用着的附件文件 id（孤儿清理时不能删的）。"""
    out = set()
    for x in all_drafts():
        if x["status"] != "sent":
            for a in x.get("atts") or []:
                if a.get("kind") == "file":
                    out.add(str(a.get("id")))
    return out


def begin_send(did, rev):
    """确认发送：草稿还是确认时那一版（rev 一致）、状态是 draft / failed -> 改成 sending。返回那一版草稿。"""
    with _Tx() as rows:
        d = next((x for x in rows if x["id"] == did), None)
        if not d:
            raise DraftError(404, "草稿不在了（可能已被删除）")
        if d["status"] == "sent":
            raise DraftError(409, "这封已经发出去了")
        if d["status"] == "sending":
            raise DraftError(409, "这封正在发送")
        if int(d.get("rev") or 0) != int(rev):
            raise DraftError(409, "草稿在你确认之后又被改过（可能是 Agent 改的）：请重新点「发送」核对一遍")
        d["status"] = "sending"
        d["error"] = ""
        d["updated"] = int(time.time())
        return dict(d)


def finish_send(did, ok, error="", message_id=""):
    with _Tx() as rows:
        d = next((x for x in rows if x["id"] == did), None)
        if not d:
            return None
        now = int(time.time())
        d["updated"] = now
        if ok:
            d["status"], d["error"], d["sent_at"] = "sent", "", now
            if message_id:
                d["message_id"] = str(message_id)[:300]
            for a in d.get("atts") or []:     # 发出后附件文件马上删（调用方删），记录里只留名字和大小
                a["gone"] = True
        else:
            d["status"], d["error"] = "failed", str(error or "发送失败")[:300]
        return dict(d)
