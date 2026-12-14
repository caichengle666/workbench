"""新邮件推到手机（2026-12-05，重点是验证码）：同步写盘后由 sync._listeners 调 on_new(账号, 新邮件 id, initial)。

用户定：默认只推验证码邮件（识别到验证码才推）；cloud-mail 同步缩到 15 秒；IMAP 照旧轮询（不做 IDLE）。
2026-12-14 起有实时收信（realtime.py：cloud-mail WebSocket、IMAP IDLE），推送到了马上同步，同样走这里。
Agent 定（实现细节）：
- 每账号通知方式 notify：off（不推）/ code（只推验证码，默认；旧账号没有这个字段 = code）/ all（全部新邮件）。
- 只推：非首次回填 / 重建回填（initial）、收件箱（本包只同步 INBOX；cloud-mail 是收件）、收信时间在 WINDOW 秒内
  （也不认比现在晚 WINDOW 秒以上的「未来」时间）的新邮件；系统设置「手机通知」里「邮件」开关关了不推；没有设备订阅不推。
- 同一轮同一账号多封合并成一条：有验证码的优先，显示最新那封的码；标题「验证码 123456 · 发件人」，正文 = 主题；
  all 模式普通邮件「新邮件 · 发件人」+ 主题；多封时正文前加「（N 封新邮件）」。点通知打开那封（/?mode=mail&id=<邮件 id>）。
  tag = mail-<账号 id>（手机上同一账号新的替换旧的）。验证码 urgency=high。
- 同一封只推一次：data/mail/notified.json（{邮件 id: 时间}，进程锁 + notified.lock 文件锁 + 原子写 0600，只留 KEEP 秒 /
  最多 KEEP_MAX 条；坏文件当空）。判断前先「认领」，认领过的不再考虑（包括 code 模式下没识别出码的）。
- IMAP 大邮件（body_state=lazy，同步时没取正文）：code 模式下取正文，每轮最多 BODY_FETCH_MAX 封、总共 BODY_FETCH_BUDGET 秒，
  取不到就当没有码（不推）。
- 隐私：验证码只进推送内容（端到端加密给推送服务）和读信页面；不进 Agent 能力结果、事件 mail.received、审计 / 操作记录、
  服务器日志（出错只打异常类型）。
- 推送在后台线程里发（ASYNC，测试可关），不占同步并发名额。
"""
import json
import os
import threading
import time

from packs.mail import otp, store

MODES = ("off", "code", "all")
DEFAULT_MODE = "code"
WINDOW = 600
KEEP = 7 * 86400
KEEP_MAX = 3000
BODY_FETCH_MAX = 5
BODY_FETCH_BUDGET = 20
ASYNC = True
_lock = threading.Lock()


def mode_of(acct):
    v = (acct or {}).get("notify")
    return v if v in MODES else DEFAULT_MODE


def _path():
    return os.path.join(store.root(), "notified.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            d = json.load(f)
        return {k: int(v) for k, v in d.items() if isinstance(k, str) and isinstance(v, (int, float))} if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def claim(ids, now=None):
    """把这些邮件记为「处理过」，返回其中以前没处理过的（同一封只推一次）。"""
    from wbcore import util as _util
    now = int(now or time.time())
    store.ensure_dir()
    with _lock, _util.FileLock(os.path.join(store.root(), "notified.lock")):
        d = _load()
        fresh = [i for i in ids if i not in d]
        for i in fresh:
            d[i] = now
        d = {k: v for k, v in d.items() if now - v < KEEP}
        if len(d) > KEEP_MAX:
            d = dict(sorted(d.items(), key=lambda kv: kv[1])[-KEEP_MAX:])
        _util.atomic_write_json(_path(), d)
    return fresh


def seen(mid):
    with _lock:
        return mid in _load()


def _fill_bodies(acct, rows):
    """IMAP lazy 邮件取正文（最多 BODY_FETCH_MAX 封、BODY_FETCH_BUDGET 秒）；失败的原样返回（当没有码）。"""
    lazy = [m for m in rows if m.get("body_state") == "lazy"][:BODY_FETCH_MAX]
    if not lazy:
        return rows
    from packs.mail.sources import SourceError, make
    deadline = time.time() + BODY_FETCH_BUDGET
    got = {}
    src = None
    try:
        src = make(acct, store.get_secret(acct["id"]))
        for m in lazy:
            if time.time() > deadline:
                break
            try:
                full = src.fetch_body(m["skey"])
            except SourceError:
                continue
            store.update_body(m["id"], full)
            got[m["id"]] = store.get_msg(m["id"]) or m
    except Exception as e:
        print("[mail] 推送前取正文失败（%s）" % type(e).__name__, flush=True)
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass
    return [got.get(m["id"], m) for m in rows]


def _sender(m):
    n = str(m.get("from_name") or "").strip() or str(m.get("from_addr") or "").strip() or "未知发件人"
    return n[:30]


def build(acct, rows, mode):
    """新邮件（新的在前）-> (title, body, url, tag, urgency) 或 None。"""
    hits = []
    for m in rows:
        code = otp.extract(m.get("subject"), m.get("text"), m.get("html"))
        hits.append((m, code))
    coded = [x for x in hits if x[1]]
    items = coded if mode == "code" else hits
    if not items:
        return None
    m, code = coded[0] if coded else items[0]
    subj = str(m.get("subject") or "").strip() or "（无主题）"
    title = ("验证码 %s · %s" % (code, _sender(m))) if code else ("新邮件 · %s" % _sender(m))
    body = subj if len(items) == 1 else "（%d 封新邮件）%s" % (len(items), subj)
    return title, body, "/?mode=mail&id=" + m["id"], "mail-" + acct["id"], "high" if code else "normal"


def handle(aid, ids, now=None):
    """真正的处理（同步调用）；返回发出的推送 (title, body, url, tag, urgency) 或 None。"""
    from wbcore import webpush
    acct = store.account(aid)
    if not acct or not ids:
        return None
    mode = mode_of(acct)
    if mode == "off":
        return None
    if webpush.prefs().get("mail", True) is False or not webpush.has_subs():
        return None
    now = time.time() if now is None else now
    rows = []
    for mid in ids:
        m = store.get_msg(mid)
        if m and now - WINDOW <= int(m.get("date") or 0) <= now + WINDOW:
            rows.append(m)
    if not rows:
        return None
    fresh = set(claim([m["id"] for m in rows], now))
    rows = [m for m in rows if m["id"] in fresh]
    if not rows:
        return None
    rows.sort(key=lambda m: (int(m.get("date") or 0), m["id"]), reverse=True)   # 新的在前（取正文也先取新的）
    if mode == "code" and acct.get("kind") == "imap":
        rows = _fill_bodies(acct, rows)
    p = build(acct, rows, mode)
    if not p:
        return None
    webpush.send(*p)
    return p


def _safe(aid, ids):
    try:
        handle(aid, ids)
    except Exception as e:   # 不打异常内容：可能带邮件主题 / 验证码
        print("[mail] 新邮件推送出错（%s）" % type(e).__name__, flush=True)


def on_new(aid, ids, initial):
    """sync._listeners 的入口：首次回填不推；其余放到后台线程。"""
    if initial or not ids:
        return
    ids = list(ids)
    if ASYNC:
        threading.Thread(target=_safe, args=(aid, ids), daemon=True, name="mail-notify-" + str(aid)).start()
    else:
        _safe(aid, ids)
