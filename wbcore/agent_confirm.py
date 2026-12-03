"""Agent 待确认队列 + 总开关「让 Agent 直接动手（能撤销的）」（2026-12-02，「内核统管」二期）。

什么时候进队列（判断在 wbcore/plugins/capabilities.ask_reason，调用方是 agent:<编号> 时）：
  - 能力登记了 ask=（send 对外发送 / delete 删除 / restore 恢复备份 / spend 花钱）：永远每次问；
  - risk="high"：每次问；
  - write 能力没登记撤销钩子（undo=）：撤销不了，每次问；
  - 总开关关着：Agent 的每次 write 都问。
  其余（有撤销钩子的 write、总开关开着）直接执行，照常记进 wbcore/journal.py，用户 7 天内能在首页撤销。

队列：data/plugin_confirms.json（沿用旧的确认卡片文件，一条记录一份状态，不另起第二套）——
  {<16 位十六进制 id>: {id, agent, caller, conv, capability, plugin, action, params, desc, title, why_kind, why,
                       status, at, expires, card_mid, done_at, decided_via, result}}
  status：pending（等用户）→ running（点了允许，正在执行）→ done / failed；denied（拒绝）；expired（TTL 秒没人处理，视为拒绝）。
  进程锁 + 文件锁（plugin_confirms.lock）+ 原子写；最多留 MAX_KEEP 条（从最旧的删）。
用户看到的：每个开着的工作台页面弹 3D 确认窗（static/agent-confirm.js，「Agent 想要 X」[拒绝] [允许这一次]），
  靠实时广播（wbcore/changes.py，数据域 agent_confirm）推到所有页面，任何一端处理后其他端的弹窗关闭；
  会话里同时发一张确认卡片（后备，ref 指向同一条记录，按卡片和点弹窗走同一个 decide()）。
结果回给 Agent：以用户消息发回会话（Agent 被叫醒），也可 GET /api/agent/plugins/confirm?id= 查。
允许这一次时才真正执行：capabilities.call(..., confirmed=True)，启停、参数再查一遍；执行成功照常记操作记录。
时钟：_now（测试可替换）。超时由后台线程（最多每 SWEEP_MAX 秒醒一次）和每次读队列时顺手处理。
"""
import json
import re
import threading
import time
import uuid

from wbcore import util as _util

TTL = 600                       # 10 分钟没人处理视为拒绝
MAX_KEEP = 200
MAX_PENDING_PER_AGENT = 5
SWEEP_MAX = 30.0
ID_RE = re.compile(r"[0-9a-f]{16}\Z")
ASK_LABELS = {"send": "对外发送", "delete": "删除", "restore": "恢复备份", "spend": "花钱"}
STATUS_TEXT = {"pending": "等你确认", "running": "执行中", "running_late": "执行较慢，仍在后台执行",
               "done": "已执行", "done_late": "执行较慢，已在后台完成", "failed": "没执行成",
               "denied": "已拒绝", "expired": "已超时（视为拒绝）"}
RESTART_UNKNOWN = "执行中服务重启，结果未知，请到相关页面核对"
PARAMS_TEXT_MAX = 1200

_lock = threading.RLock()
_now = time.time                # 测试注入时钟：patch("wbcore.agent_confirm._now", ...)
_wake = threading.Event()
_thread = [None]


# ---------------------------------------------------------------- 总开关
def direct_on():
    """「让 Agent 直接动手（能撤销的）」开着吗（默认开）。"""
    try:
        return agent_direct()
    except Exception:
        return True


def set_direct(on):
    instance_update({"agent_direct": bool(on)})
    _audit("user", "agent-direct %s" % ("on" if on else "off"))
    _bump("settings")
    _bump("agent_confirm")


# ---------------------------------------------------------------- 存储
def _file():
    return state_path("data", "plugin_confirms.json")


def _Tx():
    """with _Tx() as d: 由 util.JsonTx 锁内读写；_nochange 继续跳过不变状态的写盘。"""
    return _util.JsonTx(_file(), state_path("data", "plugin_confirms.lock"), _load, _save,
                        thread_lock=_lock, nochange_key="_nochange")


def _load():
    path = _file()
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        _backup_bad(path, "plugin_confirms.json 读不了或格式不对：%r" % (e,))
        return {}
    if not isinstance(d, dict):
        _backup_bad(path, "plugin_confirms.json 顶层格式不对")
        return {}
    good = {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, dict)}
    if len(good) != len(d):
        _backup_bad(path, "plugin_confirms.json 有不合格记录")
    return good


def _backup_bad(path, why):
    """先将损坏文件移到 .bad-*，避免后续一次正常保存覆盖仅存的原始数据。"""
    return _util.backup_bad(path, "agent-confirm", why, move=True, ignore_missing=True,
                            chmod_fatal=False, fail_message="确认队列坏文件备份失败")


def _save(d):
    if len(d) > MAX_KEEP:
        def at_key(k):
            try:
                return float(d[k].get("at") or 0)
            except (TypeError, ValueError):
                return 0.0
        processed = [k for k, v in d.items()
                     if v.get("status") != "pending" and not str(v.get("status") or "").startswith("running")]
        for k in sorted(processed, key=lambda k: (at_key(k), k))[:len(d) - MAX_KEEP]:
            d.pop(k, None)
    _util.atomic_write_json(_file(), d, mode=0o600, indent=1, makedirs=True)


def _expires(c):
    try:
        return float(c.get("expires") or (float(c.get("at") or 0) + TTL))
    except (TypeError, ValueError):
        return 0.0


def _audit(who, what):
    from wbcore.plugins import capabilities as _caps
    _caps.audit(who, what)


def _bump(t, oid="", by=""):
    try:
        _changes.bump(t, oid, by=by)
    except Exception:
        pass


# ---------------------------------------------------------------- 人话
def _short_desc(cap):
    d = str(cap.get("desc") or cap.get("name") or "")
    for sep in ("；", "（", "。", ";"):
        i = d.find(sep)
        if i > 0:
            d = d[:i]
    return d[:60]


def title_of(cap):
    """「Agent 想要 X」里的 X：<分组名> · <一句说明>。"""
    label = cap.get("label") or _caps.provider_name(cap.get("provider"))
    return ("%s · %s" % (label, _short_desc(cap)))[:90]


def params_text(params):
    """参数给人看：每个参数一行「名: 值」，字符串截 200 字，整体 ≤ PARAMS_TEXT_MAX。"""
    if not isinstance(params, dict) or not params:
        return ""
    rows = []
    for k in sorted(params):
        v = params[k]
        if v is None:
            continue
        if isinstance(v, str):
            s = v
        else:
            s = json.dumps(v, ensure_ascii=False, default=str)
        s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]+", " ", s)
        rows.append("%s: %s" % (k, s if len(s) <= 200 else s[:199] + "…"))
    out = "\n".join(rows)
    return out if len(out) <= PARAMS_TEXT_MAX else out[:PARAMS_TEXT_MAX - 1] + "…"


# ---------------------------------------------------------------- 建
def create(caller, cap, args, ctx):
    """能力注册表的确认钩子（capabilities.CONFIRM_HOOK）：建一条待确认 -> (202, dict)。
    ctx：{"conv": 会话（可空）, "agent": Agent 编号, "why": (kind, 人话)}。"""
    sweep()  # TTL 到点时即使后台线程尚未醒，也不让已过期项占用 Agent 配额
    conv = str(ctx.get("conv") or "")
    agent = str(ctx.get("agent") or "")
    kind, why = ctx.get("why") or ("high", "")
    plugin, _, action = cap["name"].partition(".")
    cid = uuid.uuid4().hex[:16]
    now = _now()
    who = journal.caller_name(caller)
    rec = {"id": cid, "agent": agent, "caller": caller, "conv": conv, "capability": cap["name"], "plugin": plugin,
           "action": action, "params": args, "desc": "%s · %s" % (cap["label"] or _caps.provider_name(cap["provider"]),
                                                                cap["desc"] or cap["name"]),
           "title": title_of(cap), "why_kind": kind, "why": why, "status": "pending", "at": int(now),
           "expires": int(now) + TTL, "card_mid": 0}
    try:
        args_key = json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        args_key = None
    with _Tx() as d:
        if args_key is not None:
            for old in d.values():
                if (old.get("status") == "pending" and old.get("agent") == agent
                        and old.get("capability") == cap["name"]):
                    try:
                        old_key = json.dumps(old.get("params") or {}, ensure_ascii=False, sort_keys=True,
                                             separators=(",", ":"), allow_nan=False)
                    except (TypeError, ValueError):
                        continue
                    if old_key == args_key:
                        d["_nochange"] = True
                        return 202, {"ok": True, "pending": True, "confirm_id": old.get("id"),
                                    "expires_in": max(0, int(_expires(old) - now)), "why": old.get("why") or why,
                                    "deduplicated": True,
                                    "msg": "相同操作已经在等待用户确认，已复用确认记录；先查结果，不要重复发起"}
        pending_n = sum(1 for old in d.values()
                        if old.get("agent") == agent and old.get("status") == "pending")
        if pending_n >= MAX_PENDING_PER_AGENT:
            d["_nochange"] = True
            return 429, {"ok": False, "error": "too_many_pending",
                         "msg": "这个 Agent 已有 %d 条操作等你确认，请先处理后再发起" % MAX_PENDING_PER_AGENT}
        d[cid] = rec
    mid = _post_card(rec, who)
    if mid:
        with _Tx() as d:
            if cid in d:
                d[cid]["card_mid"] = mid
            else:
                d["_nochange"] = True
    _audit(caller, "confirm-ask %s %s %s" % (cap["name"], cid, kind))
    _bump("agent_confirm", cid, by=who)
    _ensure_thread()
    return 202, {"ok": True, "pending": True, "confirm_id": cid, "expires_in": TTL, "why": why,
                 "msg": "这一步要用户确认（%s）：已在工作台弹窗里问用户，%d 分钟没人处理视为拒绝；"
                        "结果会以用户消息回到会话，也可 GET /api/agent/plugins/confirm?id=%s 查" % (why or "每次都要问", TTL // 60, cid)}


def _post_card(rec, who):
    """会话里的确认卡片（后备）：ref = 这条待确认，点卡片和点弹窗走同一个 decide()。"""
    conv = rec["conv"]
    try:
        if not conv or not chat_conv_ok(conv):
            return 0
        text = "【需要你确认】%s 想要：%s。%s\n参数：%s\n（工作台页面上也会弹窗；%d 分钟没人处理视为拒绝）" % (
            who, rec["title"], ("原因：" + rec["why"] + "。") if rec.get("why") else "",
            json.dumps(rec["params"], ensure_ascii=False, default=str)[:300] or "无", TTL // 60)
        return chat_append(conv, NOTIFY_SENDER, text, meta={"card": {
            "kind": "confirm", "ref": rec["id"], "title": "Agent 想要你确认",
            "buttons": [["deny", "拒绝", ""], ["approve", "允许这一次", "primary"]]}}) or 0
    except Exception as e:
        print("[agent-confirm] 会话卡片没发出：%r" % (e,), flush=True)
        return 0


def _card_done(c, done):
    try:
        if c.get("card_mid") and c.get("conv"):
            chat_card_done(c["conv"], int(c["card_mid"]), done)
    except Exception as e:
        print("[agent-confirm] 会话卡片没更新：%r" % (e,), flush=True)


def _tell(c, text):
    """结果以用户消息回到会话（Agent 会被叫醒）。"""
    conv, agent = c.get("conv") or "", c.get("agent") or ""
    if not conv:
        return
    try:
        if conv.startswith("g-") and agent:
            text = "@%s %s" % (agent, text)
        chat_append(conv, "user", text, meta=group_route_user(conv, text) if conv.startswith("g-") else None)
    except Exception as ex:
        print("[agent-confirm] 发消息失败：%r" % (ex,), flush=True)


# ---------------------------------------------------------------- 超时
def sweep():
    """把超时的 pending 标成 expired（视为拒绝），告诉 Agent、更新卡片、广播。返回处理了几条。"""
    now = _now()
    hit = []
    with _Tx() as d:
        for c in d.values():
            if c.get("status") == "pending" and now >= _expires(c):
                c["status"] = "expired"
                c["done_at"] = int(now)
                hit.append(dict(c))
        if not hit:
            d["_nochange"] = True
    for c in hit:
        _audit("core", "confirm-expire %s" % c["id"])
        _tell(c, "（工作台自动消息）超过 %d 分钟没人处理，视为拒绝，没有执行「%s」。" % (TTL // 60, c.get("desc") or c.get("capability")))
        _card_done(c, STATUS_TEXT["expired"])
        _bump("agent_confirm", c["id"])
    return len(hit)


def _next_deadline():
    with _lock:
        ds = [_expires(c) for c in _load().values() if c.get("status") == "pending"]
    return min(ds) if ds else None


def _loop():
    while True:
        try:
            dl = _next_deadline()
            wait = SWEEP_MAX if dl is None else max(0.2, min(SWEEP_MAX, dl - _now() + 0.05))
            _wake.wait(wait)
            _wake.clear()
            sweep()
        except Exception as e:
            print("[agent-confirm] 超时检查出错：%r" % (e,), flush=True)
            time.sleep(5)


def _ensure_thread():
    with _lock:
        t = _thread[0]
        if t is None or not t.is_alive():
            t = threading.Thread(target=_loop, daemon=True, name="agent-confirm-sweep")
            _thread[0] = t
            t.start()
        else:
            _wake.set()


# ---------------------------------------------------------------- 处理
def _late_complete(cid, res, journal_id=None):
    """能力 handler 晚到时回写确认结果；成功操作记录用旁路状态标记，不改 journal.status 枚举。"""
    code, out = res
    good = 200 <= code < 300 and out.get("ok", True) is not False
    with _Tx() as d:
        cur = d.get(cid)
        if not cur or cur.get("status") not in ("running", "running_late"):
            d["_nochange"] = True
            return
        cur["status"] = "done_late" if good else "failed"
        cur["result"] = out
        cur["code"] = code
        cur["done_at"] = int(_now())
        cur["msg"] = (out.get("msg") or out.get("error") or STATUS_TEXT["done_late" if good else "failed"])
        if journal_id:
            cur["journal_id"] = journal_id
        c = dict(cur)
    if good and journal_id:
        journal.mark_late(journal_id, "done_late")
    _audit("core", "confirm-late %s -> %s" % (cid, code))
    brief = json.dumps(out, ensure_ascii=False, default=str)
    if good:
        text = "我允许了这一次「%s」，执行较慢，已在后台完成。执行结果：%s" % (
            c.get("desc") or c.get("capability"), brief[:1500])
    else:
        text = "我允许了这一次「%s」，后台执行结束但没执行成：%s" % (
            c.get("desc") or c.get("capability"), brief[:1500])
    _tell(c, text)
    _card_done(c, STATUS_TEXT["done_late"] if good else STATUS_TEXT["failed"])
    _bump("agent_confirm", cid)


def decide(cid, op, via="popup"):
    """用户点了「允许这一次」（approve）/「拒绝」（deny）。-> (状态码, dict)。
    同一条只有第一个处理的算数，其余 409；允许才执行，结果回给 Agent。"""
    cid = str(cid or "")
    if op not in ("approve", "deny"):
        return 400, {"ok": False, "msg": "op 只能是 approve / deny"}
    sweep()
    now = _now()
    with _Tx() as d:
        c = d.get(cid)
        if not c:
            d["_nochange"] = True
            return 404, {"ok": False, "msg": "这个确认已经不在了"}
        if c.get("status") != "pending":
            d["_nochange"] = True
            st = c.get("status") or ""
            return 409, {"ok": False, "status": st, "msg": "已经处理过了（%s）" % STATUS_TEXT.get(st, "已失效")}
        c["status"] = "running" if op == "approve" else "denied"
        c["done_at"] = int(now)
        c["decided_via"] = via if via in ("popup", "chat") else "popup"
        c = dict(c)
    if op == "deny":
        _audit("user", "confirm-deny %s" % cid)
        _tell(c, "不执行「%s」。" % (c.get("desc") or c.get("capability")))
        _card_done(c, STATUS_TEXT["denied"])
        _bump("agent_confirm", cid)
        return 200, {"ok": True, "status": "denied", "msg": "已拒绝，告诉 Agent 了"}
    _bump("agent_confirm", cid)    # running：别的页面先把弹窗关了
    name = c.get("capability")
    caller = c.get("caller") or "agent:" + str(c.get("agent") or "")
    late_ready = threading.Event()

    def on_late(res, journal_id):
        # 先让首次批准返回和告知 Agent，再发晚到完成通知，避免消息顺序倒置。
        late_ready.wait()
        _late_complete(cid, res, journal_id)

    code, out = _caps.call(caller, name, c.get("params") or {}, {"conv": c.get("conv") or ""},
                           confirmed=True, on_late=on_late)
    if code == 504 and out.get("error") == "timeout_pending":
        try:
            with _Tx() as d:
                cur = d.get(cid)
                if cur and cur.get("status") == "running":
                    cur["status"] = "running_late"
                    cur["late_started_at"] = int(_now())
                    cur["result"] = out
                    cur["code"] = code
                    cur["msg"] = "可能还在执行，先查 /api/agent/plugins/confirm 的结果，不要直接重试"
                elif not cur:
                    d["_nochange"] = True
                c = dict(cur) if cur else c
            if c.get("status") == "running_late":
                msg = c.get("msg") or "可能还在执行，先查 /api/agent/plugins/confirm 的结果，不要直接重试"
                _audit("user", "confirm-approve %s %s -> timeout_pending" % (cid, name))
                _tell(c, msg)
                _card_done(c, STATUS_TEXT["running_late"])
                _bump("agent_confirm", cid)
                return 200, {"ok": False, "status": "running_late", "code": code, "msg": msg}
            # 仅作竞态兜底：若其他恢复逻辑已收敛了状态，不再把它改回 running_late。
            st = c.get("status") or "failed"
            return 200, {"ok": st == "done_late", "status": st, "code": c.get("code", code),
                         "msg": c.get("msg") or STATUS_TEXT.get(st, "执行结果已更新")}
        finally:
            late_ready.set()
    good = 200 <= code < 300 and out.get("ok", True) is not False
    with _Tx() as d:
        if cid in d:
            d[cid]["status"] = "done" if good else "failed"
            d[cid]["result"] = out
            d[cid]["code"] = code
        else:
            d["_nochange"] = True
    _audit("user", "confirm-approve %s %s -> %s" % (cid, name, code))
    brief = json.dumps(out, ensure_ascii=False, default=str)
    _tell(c, "我允许了这一次「%s」，执行结果：%s" % (c.get("desc") or name, brief[:1500]))
    _card_done(c, STATUS_TEXT["done" if good else "failed"])
    _bump("agent_confirm", cid)
    msg = "已执行" if good else "没执行成：%s" % str(out.get("msg") or out.get("error") or code)[:200]
    return 200, {"ok": good, "status": "done" if good else "failed", "code": code, "msg": msg}


# ---------------------------------------------------------------- 读
def public(c, now=None):
    now = _now() if now is None else now
    left = max(0, int(round(_expires(c) - now)))
    return {"id": c.get("id"), "agent": journal.caller_name(c.get("caller") or "agent:" + str(c.get("agent") or "")),
            "title": c.get("title") or c.get("desc") or c.get("capability"), "capability": c.get("capability"),
            "why": c.get("why") or "", "why_kind": c.get("why_kind") or "", "params_text": params_text(c.get("params")),
            "at": c.get("at"), "left": left, "status": c.get("status"), "status_text": STATUS_TEXT.get(c.get("status"), "")}


def pending():
    sweep()
    now = _now()
    with _lock:
        rows = [c for c in _load().values() if c.get("status") == "pending"]
    rows.sort(key=lambda c: c.get("at") or 0)
    return [public(c, now) for c in rows]


LATE_WINDOW = 30 * 60   # done_late 只回最近 30 分钟内完成的；running_late 一直回到它结束（重启会被 L2 改成 failed）


def late_recent(limit=20):
    """给工作台只读展示最近的慢执行状态；不会混进可批准的 pending 队列。

    只回最近的：done_late 超过 LATE_WINDOW 就不再返回，免得几天前的旧结果每次开页都被前端翻出来。
    每条带 late_age（距状态变化过了多少秒，以服务端时钟为准），前端据此只提示最近几分钟内的。"""
    now = _now()
    with _lock:
        rows = [c for c in _load().values() if c.get("status") in ("running_late", "done_late")]
    out = []
    for c in rows:
        t = (c.get("done_at") if c.get("status") == "done_late" else c.get("late_started_at")) or c.get("at") or 0
        age = max(0, int(now - t))
        if c.get("status") == "done_late" and age > LATE_WINDOW:
            continue
        out.append((t, age, c))
    out.sort(key=lambda r: r[0], reverse=True)
    res = []
    for t, age, c in out[:max(1, int(limit))]:
        d = public(c, now)
        d["late_age"] = age
        res.append(d)
    return res


def get(cid):
    """Agent 查一条：GET /api/agent/plugins/confirm?id=。"""
    sweep()
    with _lock:
        c = _load().get(str(cid or ""))
    if not c:
        return 404, {"ok": False, "msg": "没有这个确认"}
    return 200, {"ok": True, "confirm": dict({k: c.get(k) for k in ("id", "plugin", "action", "capability", "status", "result",
                                                                     "at", "done_at", "expires", "why", "msg")},
                                             status_text=STATUS_TEXT.get(c.get("status"), ""))}


# ---------------------------------------------------------------- 浏览器接口（登录 + X-WB；POST 再查同源，handler.py）
def api_list():
    """GET /api/agent-confirm：pending 队列及最近的只读慢执行状态。"""
    _ensure_thread()
    return 200, {"ok": True, "direct": direct_on(), "ttl": TTL, "items": pending(), "late": late_recent()}


def api_decide(payload):
    """POST /api/agent-confirm/decide {id, op: approve|deny}。"""
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "格式不对"}
    cid, op = payload.get("id"), payload.get("op")
    if not isinstance(cid, str) or not ID_RE.fullmatch(cid):
        return 400, {"ok": False, "msg": "id 不对"}
    if op not in ("approve", "deny"):
        return 400, {"ok": False, "msg": "op 只能是 approve / deny"}
    return decide(cid, op, "popup")


def api_switch(payload):
    """POST /api/agent-confirm/switch {on: true|false}：系统设置里的总开关。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("on"), bool):
        return 400, {"ok": False, "msg": "on 要是 true / false"}
    try:
        set_direct(payload["on"])
    except ValueError as e:
        return 400, {"ok": False, "msg": str(e)[:200]}
    return 200, {"ok": True, "direct": direct_on()}


def direct_route_block():
    """Agent 直通写路由（/api/agent/jot/*、/api/agent/files/version，不经能力注册表、没法弹窗）在总开关关着时拒绝。
    -> 空串（放行）或给 Agent 的人话。"""
    if direct_on():
        return ""
    return ("用户关掉了「让 Agent 直接动手」：这条直通写接口暂停，请改用能力（POST /api/agent/plugins/call，"
            "如 notes.save_version / notes.create / files.save_version），会在工作台弹窗里问用户")


# ---- 跨模块引用（放文件末尾，避免循环导入）----
from wbcore.config import NOTIFY_SENDER, agent_direct, instance_update, state_path  # noqa: E402
from wbcore.chat import chat_append, chat_card_done, chat_conv_ok, group_route_user  # noqa: E402
from wbcore import changes as _changes  # noqa: E402
from wbcore import journal  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402


def _recover_running():
    """服务重启后，之前正在执行或等待晚到回写的结果未知，不能假报成功。"""
    hit = []
    with _Tx() as d:
        for c in d.values():
            if c.get("status") in ("running", "running_late"):
                c["status"] = "failed"
                c["msg"] = RESTART_UNKNOWN
                c["result"] = {"ok": False, "error": "result_unknown", "msg": RESTART_UNKNOWN}
                c.pop("journal_id", None)
                c["done_at"] = int(_now())
                hit.append(dict(c))
        if not hit:
            d["_nochange"] = True
    for c in hit:
        _audit("core", "confirm-restart %s" % c["id"])
        _tell(c, RESTART_UNKNOWN)
        _card_done(c, "执行中服务重启，结果未知")
        _bump("agent_confirm", c["id"])
    return len(hit)


try:
    _recover_running()
except Exception as e:
    print("[agent-confirm] 重启状态恢复失败：%r" % (e,), flush=True)
