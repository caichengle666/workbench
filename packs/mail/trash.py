"""邮件删除（2026-12-03）：「删除」= 移到邮件服务器的垃圾箱，可撤销（从垃圾箱移回原文件夹）。**不做永久删除**——
唯一例外是 cloud-mail：它没有垃圾箱、也没有按封恢复的接口，只能永久删除，所以页面先弹确认、Agent 每次问。

按账号类型：
- IMAP（Gmail 用 Google 登录 / 应用专用密码、QQ、163、126、腾讯企业邮、Outlook 企业、自定义）：sources/imap.py 的 trash() /
  untrash()：按 LIST 的 \\Trash 特殊用途找垃圾箱（没有就按常见名字），MOVE 或 COPY + \\Deleted + 只清这一封；
  找不到垃圾箱就报错、什么也不动，绝不降级成永久删除。撤销时在垃圾箱里按 COPYUID / Message-ID 找回这封再移回收件箱。
- cloud-mail：sources/cloudmail.py 的 delete()（DELETE /api/email/delete 或管理员的 /api/allEmail/delete），永久。

本地缓存：移到垃圾箱后缓存行挪进 store 的 trashed 表（收件箱、未读数、首页卡片马上看不到），撤销时原样放回（邮件 id 不变），
保留 store.TRASH_KEEP（7 天，同 Agent 操作记录）；cloud-mail 永久删除直接删缓存行。每次都 changes.bump("mail")。

入口：浏览器 POST /api/mail/trash {id, confirm?}、POST /api/mail/untrash {id}（packs/mail/pack.py）；
能力 mail.trash {id}（write，undo=撤销钩子，ask_if：cloud-mail 的那一次 ask=delete，每次问）。
"""
import threading
import time

from packs.mail import store
from packs.mail.sources import SourceError, make
from wbcore import changes as _changes

_busy = set()            # 正在删 / 正在撤销的邮件 id（进程内防重复点）
_busy_lock = threading.Lock()


class TrashError(Exception):
    def __init__(self, code, msg, **extra):
        Exception.__init__(self, msg)
        self.code = int(code)
        self.msg = str(msg)[:300]
        self.extra = extra


def _code_of(e):
    """SourceError 的种类 -> HTTP 状态码。"""
    if e.kind in ("network", "timeout", "protocol"):
        return 502
    if e.kind == "gone":
        return 410
    return 400   # auth / reauth / config / unsupported / too_large：要用户改设置或换个办法


def is_permanent(acct):
    """这个账号的「删除」是不是永久删除（cloud-mail）。"""
    return bool(acct) and acct.get("kind") == "cloudmail"


def describe(acct):
    """给页面（读信弹窗）：这个账号的删除是什么样的。"""
    if not acct:
        return {"can": False, "permanent": False, "note": "账号已删除"}
    if is_permanent(acct):
        return {"can": True, "permanent": True,
                "note": "cloud-mail 没有垃圾箱，删除是永久的：删了在工作台和 cloud-mail 里都找不回来"}
    return {"can": True, "permanent": False, "note": "移到邮箱服务器的垃圾箱，可以撤销"}


def _enter(mid):
    with _busy_lock:
        if mid in _busy:
            raise TrashError(409, "这封正在处理，稍等再点")
        _busy.add(mid)


def _leave(mid):
    with _busy_lock:
        _busy.discard(mid)


def trash(mid, confirm_permanent=False):
    """删一封 -> {ok, msg, undoable, permanent, at, subject, account}；不成 raise TrashError(状态码, 人话)。
    cloud-mail（永久删除）要 confirm_permanent=True，否则 409 + need_confirm（页面先弹确认）。"""
    store.sweep_trashed()
    _enter(mid)
    try:
        m = store.get_msg(mid)
        if not m:
            t = store.trashed_get(mid)
            if t and t.get("status") == "trashed":
                raise TrashError(409, "这封已经在垃圾箱里了")
            raise TrashError(404, "邮件不在了（可能已经删除或被清理）")
        a = store.account(m["account"])
        if not a:
            raise TrashError(409, "这封邮件的账号已经删除了")
        subj = (m.get("subject") or "").strip() or "（无主题）"
        base = {"subject": subj[:120], "account": a.get("name") or "", "account_id": a["id"]}
        if is_permanent(a) and not confirm_permanent:
            raise TrashError(409, "cloud-mail 没有垃圾箱，删除是永久的，要先确认", need_confirm=True, permanent=True)
        src = None
        try:
            src = make(a, store.get_secret(a["id"]))
            if is_permanent(a):
                src.delete(m["skey"], m.get("to_addr") or "")
                res = {"permanent": True}
            else:
                res = src.trash(m["skey"], m.get("msgid") or "")
        except SourceError as e:
            raise TrashError(_code_of(e), e.msg, kind=e.kind)
        finally:
            if src is not None:
                src.close()
        at = int(time.time())
        if res.get("permanent"):
            store.drop_local(mid)
            out = dict(base, ok=True, undoable=False, permanent=True, at=at,
                       msg="已永久删除「%s」（cloud-mail 没有垃圾箱，找不回来）" % subj[:40])
        elif res.get("gone"):
            store.drop_local(mid)
            out = dict(base, ok=True, undoable=False, permanent=False, at=at, gone=True,
                       msg="服务器上已经没有这封了（可能在别处删了），已从列表移除")
        else:
            info = {k: res.get(k) for k in ("folder", "trash", "trash_name", "uv", "uid", "tuv", "tuid", "msgid", "mode")}
            store.trash_local(mid, info, at)
            box = res.get("trash_name") or "垃圾箱"
            msg = "已移到垃圾箱「%s」" % box
            if res.get("mode") == "flagged":
                msg += ("。这个服务器不支持只清除一封（没有 UIDPLUS），收件箱里还有别的标了删除的信，为了不误删它们，"
                        "收件箱里的原信只标了删除、没有清除，邮箱网页版里可能还看得到")
            out = dict(base, ok=True, undoable=True, permanent=False, at=at, mode=res.get("mode"), trash=box, msg=msg)
        _changes.bump("mail", mid)
        return out
    finally:
        _leave(mid)


def untrash(mid, at=None):
    """撤销：把这封从垃圾箱移回收件箱 -> {ok, msg, id, restored}；不成 raise TrashError。
    at 给了（Agent 操作记录的撤销令牌）就要对得上这一次删除。"""
    t = store.trashed_get(mid)
    if not t:
        raise TrashError(404, "没有这封的删除记录（超过 7 天或已经清理），请到邮箱网页版的垃圾箱里找")
    if t.get("status") != "trashed":
        raise TrashError(409, "这封已经移回收件箱了")
    if at is not None and int(at or 0) != int(t.get("at") or 0):
        raise TrashError(409, "这封之后又被删过一次，这条撤销不对应了")
    a = store.account(t["account"])
    if not a:
        raise TrashError(410, "这封邮件的账号已经删除了，撤销不了")
    _enter(mid)
    try:
        t = store.trashed_get(mid)   # 拿到锁后再看一次（并发撤销）
        if not t or t.get("status") != "trashed":
            raise TrashError(409, "这封已经移回收件箱了")
        src = None
        try:
            src = make(a, store.get_secret(a["id"]))
            res = src.untrash(t.get("info") or {})
        except SourceError as e:
            raise TrashError(_code_of(e), e.msg, kind=e.kind)
        finally:
            if src is not None:
                src.close()
        put = store.restore_local(mid, res.get("key") or "")
        row = t.get("row") or {}
        subj = (row.get("subject") or "").strip() or "（无主题）"
        _changes.bump("mail", mid)
        return {"ok": True, "id": mid if put else "", "restored": put,
                "msg": "已把「%s」移回收件箱" % subj[:40] + ("" if put else "（下一次同步后出现）")}
    finally:
        _leave(mid)
