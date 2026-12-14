"""后台同步：按账号的间隔轮询，账号之间互不影响。

- kick() 由 r.refresh 每分钟调一次（内核的取数循环是串行的，所以这里只发起、不等）：到点的账号各起一个线程；
  同一个账号同时只有一个同步在跑（_running），全局最多 PARALLEL 个账号同时同步。
- 失败：记在账号状态上（kind + 人话），按 1、2、4…倍间隔退避，最多 60 分钟；认证失败至少隔 30 分钟，
  连续 3 次认证失败就暂停自动同步（paused=auth），等用户改密码 / 点「测试连接」「立即同步」。
  Google 登录的令牌失效（SourceError("reauth")）：立刻暂停（paused=reauth），不再自动重试，等用户「重新登录」。
- 每次同步有总时限（SYNC_BUDGET 秒），到点就把已拉到的先存下、游标停在连续拉完的位置，下一轮接着拉。
- 新邮件（非首次回填）写盘后发事件 mail.received（每轮每账号最多 EVENTS_MAX 个，新的在前）。
- 删账号时 cancel(id)：正在跑的同步会尽快停下，写库前再确认账号还在。
- 快速轮询（2026-12-05，用户定：cloud-mail 缩到 15 秒）：cloud-mail 账号可选 15 / 30 / 60 秒（账号字段 fast，秒；0 = 用分钟档
  interval；旧 cloud-mail 账号没有这个字段 = 15 秒）。IMAP 没有秒级档（用户定：照旧轮询；2026-12-14 起另有 IDLE 实时收信，见下）。
  refresh() 每分钟一次之外，另有一个后台线程每 FAST_TICK 秒 fast_tick()，只踢到期的快速账号；它靠 refresh() 的心跳判断
  本包还启用着（超过 BEAT_MAX 秒没心跳 = 包停用了，什么也不做）。同一账号仍由 _running 保证不并发。
  后台定时同步传 SyncCtx(quick=True)，来源可以用短期缓存少发请求（cloud-mail 每轮尽量 1 个请求）；「立即同步」不用缓存。
- 实时收信（2026-12-14，用户定，见 realtime.py）：cloud-mail WebSocket / IMAP IDLE 推送到了就 wake(账号)——不等轮询，马上跑
  一次后台同步（quick，cloud-mail 走增量接口），照常写库、发事件、推验证码；正在同步就记一笔（_again），跑完再补一次。
  实时连着时 interval_s 放慢（cloud-mail 180 秒、IMAP 至少 15 分钟），断了恢复原间隔。快速调度线程每跳顺带 realtime.reconcile()
  起 / 停连接；包停用（心跳断了或插件页关了）realtime.stop_all()。
"""
import threading
import time

from packs.mail import store
from packs.mail.sources import SourceError, SyncCtx, make, ERROR_LABEL

PARALLEL = 3
SYNC_BUDGET = 150
EVENTS_MAX = 20
BACKOFF_MAX = 3600
AUTH_MIN_BACKOFF = 1800
AUTH_PAUSE_AFTER = 3
MAX_NEW_PER_SYNC = 1000
FAST_CHOICES = (15, 30, 60)   # cloud-mail 的秒级档
FAST_DEFAULT = 15
FAST_MIN = 15
FAST_TICK = 5
BEAT_MAX = 180
_fast = {"beat": 0.0, "thread": None}

_lock = threading.Lock()
_running = {}          # 账号 id -> 开始时间
_cancelled = set()
_again = set()         # 同步中又来了实时推送：跑完再补一次（2026-12-14）
_sem = threading.BoundedSemaphore(PARALLEL)
_listeners = []        # fn(account_id, new_ids, initial)：pack 登记，用来发事件


def running(aid=None):
    with _lock:
        return (aid in _running) if aid else dict(_running)


def cancel(aid):
    with _lock:
        _cancelled.add(aid)
        _again.discard(aid)


def _is_cancelled(aid):
    with _lock:
        return aid in _cancelled


def status_of(aid):
    st = store.get_state(aid).get("_sync") or {}
    st = dict(st)
    st["running"] = running(aid)
    return st


def _save_sync(aid, patch):
    s = store.get_state(aid)
    cur = dict(s.get("_sync") or {})
    cur.update(patch)
    s["_sync"] = cur
    store.put_state(aid, s)


def fast_s(acct):
    """账号的秒级同步间隔：只有 cloud-mail 有；没设过（旧账号 / 乱值）= FAST_DEFAULT，0 = 用分钟档。"""
    if (acct or {}).get("kind") != "cloudmail":
        return 0
    v = acct.get("fast")
    if v == 0 and not isinstance(v, bool):
        return 0
    if isinstance(v, int) and not isinstance(v, bool) and v in FAST_CHOICES:
        return v
    return FAST_DEFAULT


def base_interval_s(acct):
    """账号设置的同步间隔（秒），不看实时连接。"""
    f = fast_s(acct)
    if f:
        return max(FAST_MIN, f)
    try:
        return max(60, int(acct.get("interval") or 5) * 60)
    except (TypeError, ValueError):
        return 300


def interval_s(acct):
    """实际同步间隔（秒）：实时推送连着时放慢成兜底轮询（2026-12-14）。"""
    base = base_interval_s(acct)
    try:
        from packs.mail import realtime
        return max(base, realtime.live_interval(acct))
    except Exception:
        return base


def reschedule(aid, acct=None):
    """改了间隔：下一次同步不晚于「现在 + 新间隔」。"""
    acct = acct or store.account(aid)
    if not acct:
        return
    s = store.get_state(aid)
    cur = dict(s.get("_sync") or {})
    nxt = int(time.time()) + interval_s(acct)
    if float(cur.get("next_at") or 0) > nxt:
        cur["next_at"] = nxt
        s["_sync"] = cur
        store.put_state(aid, s)


def due(acct, now=None):
    now = time.time() if now is None else now
    if not acct.get("enabled", True):
        return False
    st = store.get_state(acct["id"]).get("_sync") or {}
    if st.get("paused"):
        return False
    return now >= float(st.get("next_at") or 0)


def kick(force=None, fast_only=False, only=None):
    """到点的（或 force 里点名的）账号各起一个同步线程。返回这次起了哪些账号。
    fast_only（2026-12-05）：只看秒级档的账号（快速调度线程用）。only（2026-12-14）：只看这些账号（实时推送用，不强制）。"""
    started = []
    for a in store.accounts():
        aid = a["id"]
        if only is not None and aid not in only:
            continue
        forced = bool(force) and aid in force
        if fast_only and not forced and not fast_s(a):
            continue
        if not forced and not due(a):
            continue
        if not forced and not a.get("enabled", True):
            continue
        with _lock:
            if aid in _running:
                continue
            _running[aid] = time.time()
            _cancelled.discard(aid)
        threading.Thread(target=_run, args=(aid, forced), daemon=True, name="mail-sync-" + aid).start()
        started.append(aid)
    return started


KEEPALIVE_DAYS = 30   # Google 的 refresh token 六个月不用会失效；停用 / 暂停的账号也每 30 天刷新一次保活
_keepalive_running = set()


def _keepalive_one(aid):
    from packs.mail import oauth
    try:
        oauth.access_token(aid, force=True)
        st = store.get_state(aid)
        st["_keepalive"] = int(time.time())
        if store.account(aid):
            store.put_state(aid, st)
    except SourceError as e:
        if e.kind == "reauth" and store.account(aid):
            _save_sync(aid, {"paused": "reauth", "last_error": e.msg, "error_kind": e.kind, "last_try": int(time.time())})
        print("[mail] 账号 %s 令牌保活失败（%s）" % (aid, e.kind), flush=True)
    except Exception as e:
        print("[mail] 账号 %s 令牌保活出错：%r" % (aid, e), flush=True)
    finally:
        with _lock:
            _keepalive_running.discard(aid)


def keepalive(now=None):
    """Google 登录的账号：最近 KEEPALIVE_DAYS 天里既没同步成功、也没保活过，就后台刷新一次令牌。
    已经标「需要重新登录」的不碰（令牌已失效）。返回这次起了哪些账号。"""
    now = time.time() if now is None else now
    started = []
    for a in store.accounts():
        aid = a["id"]
        if not store.get_oauth(aid).get("refresh_token"):
            continue
        st = store.get_state(aid)
        sync_st = st.get("_sync") or {}
        if sync_st.get("paused") == "reauth":
            continue
        last = max(float(sync_st.get("last_ok") or 0), float(st.get("_keepalive") or 0))
        if now - last < KEEPALIVE_DAYS * 86400:
            continue
        with _lock:
            if aid in _keepalive_running or aid in _running:
                continue
            _keepalive_running.add(aid)
        threading.Thread(target=_keepalive_one, args=(aid,), daemon=True, name="mail-keepalive-" + aid).start()
        started.append(aid)
    return started


def wake(aid):
    """实时推送说有新信（2026-12-14）：马上跑一次后台同步（quick），不等轮询。暂停 / 停用的账号不管；
    正在同步就记下（_again），那一轮跑完再补一次。返回是否起了同步。"""
    a = store.account(aid)
    if not a or not a.get("enabled", True):
        return False
    with _lock:
        if aid in _running:
            _again.add(aid)
            return False
        st = store.get_state(aid)
        cur = dict(st.get("_sync") or {})
        if cur.get("paused"):
            return False
        cur["next_at"] = 0   # 在锁里改：这时不会有同步线程同时写游标
        st["_sync"] = cur
        store.put_state(aid, st)
    return bool(kick(only=[aid]))


def _pack_on():
    try:
        from wbcore.plugins import packs as _ext
        return _ext.enabled("mail")
    except Exception:
        return True


def _realtime(on):
    try:
        from packs.mail import realtime
        if on:
            realtime.reconcile()
        else:
            realtime.stop_all()
    except Exception as e:
        print("[mail] 实时连接调度出错：%r" % (e,), flush=True)


def fast_tick(now=None):
    """快速调度的一跳：本包还在（refresh 心跳没断）就踢到期的秒级账号。返回起了哪些账号。
    顺带起 / 停实时连接（2026-12-14）：包停用了全部停掉。"""
    now = time.time() if now is None else now
    if now - _fast["beat"] > BEAT_MAX or not _pack_on():
        _realtime(False)
        return []
    _realtime(True)
    return kick(fast_only=True)


def realtime_nudge():
    """改了 / 删了账号：包启用着就马上对一遍实时连接（不等下一跳）。"""
    if time.time() - _fast["beat"] <= BEAT_MAX and _pack_on():
        _realtime(True)


def _fast_loop():
    while True:
        time.sleep(FAST_TICK)
        try:
            fast_tick()
        except Exception as e:
            print("[mail] 快速同步调度出错：%r" % (e,), flush=True)


def ensure_fast():
    """起快速调度线程（进程里只起一个）。"""
    with _lock:
        t = _fast["thread"]
        if t is not None and t.is_alive():
            return False
        t = threading.Thread(target=_fast_loop, daemon=True, name="mail-fast-sync")
        _fast["thread"] = t
    t.start()
    return True


def refresh():
    """r.refresh 的入口（每分钟）。出错只打日志。顺带记心跳、确保快速调度线程在跑。"""
    _fast["beat"] = time.time()
    try:
        ensure_fast()
    except Exception as e:
        print("[mail] 快速同步线程启动失败：%r" % (e,), flush=True)
    try:
        kick()
    except Exception as e:
        print("[mail] 同步调度出错：%r" % (e,), flush=True)
    _realtime(True)
    try:
        keepalive()
    except Exception as e:
        print("[mail] 令牌保活调度出错：%r" % (e,), flush=True)


def _backoff(acct, fails, kind):
    base = max(FAST_MIN, interval_s(acct))
    wait = min(BACKOFF_MAX, base * (2 ** max(0, fails - 1)))
    if kind in ("auth", "reauth"):
        wait = max(wait, AUTH_MIN_BACKOFF)
    return wait


def run_now(aid, forced=True):
    """同步一个账号（当前线程跑完）。测试和「立即同步」都走这里；返回 (ok, 消息, 新邮件数)。"""
    with _lock:
        if aid in _running:
            return False, "正在同步，请稍等", 0
        _running[aid] = "inline"
        _cancelled.discard(aid)
    return _run(aid, forced, inline=True)


def _run(aid, forced, inline=False):
    got = False
    try:
        got = _sem.acquire(timeout=600)
        if not got:
            return False, "同时同步的账号太多，稍后再试", 0
        return _sync_one(aid, forced)
    except Exception as e:   # 兜底：不让线程把异常抛到外面
        print("[mail] 账号 %s 同步出错：%r" % (aid, e), flush=True)
        try:
            _save_sync(aid, {"last_error": "同步出错（详情在服务器日志）", "error_kind": "protocol",
                             "last_try": int(time.time()), "next_at": int(time.time()) + 600})
        except Exception:
            pass
        return False, "同步出错", 0
    finally:
        if got:
            _sem.release()
        with _lock:
            _running.pop(aid, None)
            _cancelled.discard(aid)
            again = aid in _again
            _again.discard(aid)
        if again:
            try:
                wake(aid)   # 同步期间又来了实时推送：补一次
            except Exception as e:
                print("[mail] 账号 %s 补同步出错：%r" % (aid, e), flush=True)


def _sync_one(aid, forced):
    acct = store.account(aid)
    if not acct:
        return False, "账号不在了", 0
    now = int(time.time())
    st = store.get_state(aid)
    sync_st = dict(st.get("_sync") or {})
    secret = store.get_secret(aid)
    src = None
    try:
        src = make(acct, secret)
        ctx = SyncCtx(known_keys=store.known_keys(aid), days=int(acct.get("days") or 30),
                      max_msgs=int(acct.get("max") or 500), deadline=time.time() + SYNC_BUDGET,
                      cancelled=lambda: _is_cancelled(aid), limits={"max_new": MAX_NEW_PER_SYNC}, quick=not forced)
        cursor = {k: v for k, v in st.items() if k != "_sync"}
        res = src.sync(cursor, ctx)
    except SourceError as e:
        fails = int(sync_st.get("fails") or 0) + 1
        auth_fails = (int(sync_st.get("auth_fails") or 0) + 1) if e.kind == "auth" else 0
        patch = {"last_try": now, "last_error": e.msg, "error_kind": e.kind, "fails": fails, "auth_fails": auth_fails,
                 "next_at": now + _backoff(acct, fails, e.kind)}
        if e.kind == "auth" and auth_fails >= AUTH_PAUSE_AFTER:
            patch["paused"] = "auth"
        if e.kind == "reauth":
            patch["paused"] = "reauth"
        if not _is_cancelled(aid) and store.account(aid):
            _save_sync(aid, patch)
        print("[mail] 账号 %s 同步失败（%s）：%s" % (aid, e.kind, e.msg), flush=True)
        return False, e.msg, 0
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:
                pass
    # 写缓存：游标 + 同步状态一起写（apply_sync 写游标，_sync 随后补上）
    res.state["_sync"] = dict(sync_st, last_try=now, last_ok=int(time.time()), last_error="", error_kind="",
                              fails=0, auth_fails=0, paused="",
                              next_at=int(time.time()) + interval_s(acct),
                              partial=bool(res.state.get("done_initial") is False))
    new_ids = store.apply_sync(aid, res, lambda: bool(store.account(aid)) and not _is_cancelled(aid))
    if not store.account(aid):
        return False, "账号已删除", 0
    try:
        if new_ids or res.reset or forced or not fast_s(acct):   # 秒级账号没新信时不用每 15 秒清一遍
            store.prune(aid, max(10, int(acct.get("max") or 500)))
            store.prune_total(int(store.settings().get("cache_mb") or 512) * 1024 * 1024)
    except Exception as e:
        print("[mail] 清理缓存出错：%r" % (e,), flush=True)
    if new_ids and not res.initial:
        for fn in list(_listeners):
            try:
                fn(aid, new_ids[:EVENTS_MAX], res.initial)
            except Exception as e:
                print("[mail] 新邮件通知出错：%r" % (e,), flush=True)
    n = len(new_ids)
    return True, ("收到 %d 封新邮件" % n) if n else "没有新邮件", n


def resume(aid, clear_error=False):
    """用户改了密码 / 测试连接成功 / 重新用 Google 登录：解除暂停，下一轮马上同步。"""
    s = store.get_state(aid)
    cur = dict(s.get("_sync") or {})
    cur.update(paused="", next_at=0, auth_fails=0)
    if clear_error:
        cur.update(last_error="", error_kind="", fails=0)
    s["_sync"] = cur
    store.put_state(aid, s)


def error_label(kind):
    return ERROR_LABEL.get(kind, "")
