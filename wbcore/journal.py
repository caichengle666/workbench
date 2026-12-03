"""Agent 操作记录与撤销（2026-12-02，「内核统管」一期：只增不改，权限逻辑不动）。

Agent（调用方 agent:<编号>）或联动规则（rule:<规则 id>）每次**成功**调用 write 能力，能力注册表（wbcore/plugins/capabilities.py）
在 handler 线程里调 record() 记一条；用户在首页卡片「Agent 最近做了什么」/ 弹窗里看，每条一键撤销（POST /api/agent-actions/undo）。

提供方怎么登记（docs/PLUGIN_DEV.md §19）：
    r.capability("notes.create", fn, mode="write", undo=undo_fn)
    fn 里成功以后：ctx.journal("note", nid, name="标题", summary="新建随手记「标题」", undo={"id": nid, "rev": 1})
    undo_fn(entry, ctx) -> (状态码, dict) 或 dict；entry 有 id / at / cap / caller / ref / undo（上面那个 dict）/ snap（留底，可能为 None）。
  没登记 undo 的 write 能力照样记，标「不能撤销」；登记了但 handler 没调 ctx.journal 的也标「不能撤销」（没留撤销信息）。

存储（运行态，不进 Git，不进备份）：
  data/agent_actions.json       {"version": 1, "items": [旧的在前]}；进程锁 + 文件锁（agent_actions.lock）+ 原子写，0600。
                                文件坏了先备份成 agent_actions.json.bad-<时间>-<随机> 再当空的（同 rules.json）。
  data/agent_actions_snap/<id>.json   留底（改之前的字段，如待办原标题、草稿原内容），目录 0700、文件 0600；
                                条目过期（7 天）、被挤掉、撤销成功后删掉。列表接口从不返回留底。
每条：id、at、caller、agent（显示名）、cap、provider、ref{type, id, name, url}、summary（一句人话，不含正文）、
      undo（撤销要的令牌：对象 id、版本号 / 指纹；不含正文、不含密钥）、snap（有没有留底）、undoable、reason（不能撤的原因）、
      status（done / undone / undo_failed / expired）、undone_at、fail_code / fail_msg（撤销失败时）、undo_of（撤销本身那条记录）。
上限：最多 MAX_ENTRIES 条（多了从最旧的删，连同留底）；KEEP_DAYS 天内能撤销，过了只显示（标 expired，留底删掉）；
      DROP_DAYS（30）天后整条自动删掉（2026-12-02 用户反馈「记录删不掉、清不空」后加）。
删除 / 清空（2026-12-02）：POST /api/agent-actions/delete {id}（连同它的撤销记录、留底一起删）、POST /api/agent-actions/clear
      （全部记录 + 全部留底）。只删记录，不动对象本身；和记一条、撤销用同一把锁（_Tx），正在撤销的那条 409。
列表默认把「撤销：…」那条（undo_of）折叠进原条目：原条目已经有 status: undone + undone_at，撤销记录不单独占一行。
记录失败绝不影响能力调用本身：record() 从不抛异常，只打一行服务器日志。
"""
import json
import os
import re
import secrets
import threading
import time

from wbcore import util as _util

MAX_ENTRIES = 500
KEEP_DAYS = 7
KEEP_SECONDS = KEEP_DAYS * 86400
DROP_DAYS = 30                  # 超过这么多天的记录整条删掉（连同撤销记录、留底）
DROP_SECONDS = DROP_DAYS * 86400
SNAP_MAX = 256 * 1024          # 一份留底（JSON）最多这么大，超了这条就不能撤销
NAME_MAX = 60
SUMMARY_MAX = 120
REASON_MAX = 120
UNDO_MAX = 4096                 # 撤销令牌（JSON）上限
LIST_MAX = 100
HOME_N = 5
EMPTY_TEXT = "这里暂时没有记录。Agent 帮你建的、改的都会记在这里，%d 天内能一键撤销" % KEEP_DAYS
ID_RE = re.compile(r"a-[0-9a-f]{12}\Z")
REF_TYPE_RE = re.compile(r"[a-z][a-z0-9_]{0,23}\Z")
STATUSES = ("done", "undone", "undo_failed", "expired")
STATUS_TEXT = {"done": "", "undone": "已撤销", "undo_failed": "撤销没成", "expired": "已过期"}
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")

_lock = threading.RLock()
_busy = set()                  # 正在撤销的条目 id（同一条并发撤销：后来的 409）
_orphan_at = [0.0]             # 上次清理孤儿留底的时间


def _now():
    """现在的时间（测试注入：patch.object(journal, "_now", lambda: …)）。"""
    return time.time()


# ---------------------------------------------------------------- 路径
def _file():
    return state_path("data", "agent_actions.json")


def _snap_dir():
    return state_path("data", "agent_actions_snap")


def _snap_path(eid):
    return os.path.join(_snap_dir(), eid + ".json")


def _text(v, n):
    v = _CTRL.sub(" ", v if isinstance(v, str) else ("" if v is None else str(v))).strip()
    return v if len(v) <= n else v[:n - 1] + "…"


# ---------------------------------------------------------------- 读写
def _backup_bad(path, why):
    return _util.backup_bad(path, "journal", why, success_note="，按空记录继续")


def _valid(e):
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and ID_RE.fullmatch(e["id"])
            and isinstance(e.get("at"), int) and isinstance(e.get("cap"), str) and e.get("status") in STATUSES)


def _load():
    """全部记录（旧的在前）。文件不存在 = 空；坏了（读不了 / 形状不对）先备份再删掉、当空的；
    坏掉的单条丢掉（整份先备份，再只把好的写回）。调用方持进程锁 + 文件锁。"""
    path = _file()
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        rows = d.get("items") if isinstance(d, dict) else None
        if not isinstance(rows, list):
            raise ValueError("格式不对")
    except FileNotFoundError:
        return []
    except Exception:
        _backup_bad(path, "agent_actions.json 读不了或格式不对")
        try:
            os.remove(path)
        except OSError:
            pass
        return []
    good = [e for e in rows if _valid(e)]
    if len(good) != len(rows):
        _backup_bad(path, "agent_actions.json 里有 %d 条记录不合格" % (len(rows) - len(good)))
        try:
            _save(good)      # 只留好的写回去，免得每次读都再备份一份
        except Exception as e:
            print("[journal] 写回好的记录失败：%r" % e, flush=True)
    return good


def _save(rows):
    _util.atomic_write_json(_file(), {"version": 1, "items": rows}, mode=0o600, makedirs=True)


def _tx_commit(rows):
    _tidy(rows)
    _save(rows)


def _Tx():
    """with _Tx() as rows: 由 util.JsonTx 锁内读写，提交前保留 journal 的整理行为。"""
    return _util.JsonTx(_file(), state_path("data", "agent_actions.lock"), _load, _save,
                        thread_lock=_lock, on_commit=_tx_commit)


def _remove_snap(eid):
    try:
        os.remove(_snap_path(eid))
    except FileNotFoundError:
        pass
    except OSError as e:
        print("[journal] 留底删不掉：%r" % e, flush=True)


def _tidy(rows, now=None):
    """过期的标 expired 并删留底；超过 DROP_DAYS 天的整条删；超过 MAX_ENTRIES 从最旧的删（连同留底）；
    原条目没了的撤销记录一起删；隔一阵清一次孤儿留底。调用方持锁。-> 记录有没有变（要不要写回）。"""
    now = _now() if now is None else now
    n0, changed = len(rows), False
    old = [e for e in rows if now - e["at"] > DROP_SECONDS]
    if old:
        for e in old:
            if e.get("snap"):
                _remove_snap(e["id"])
        rows[:] = [e for e in rows if now - e["at"] <= DROP_SECONDS]
    for e in rows:
        if e["status"] in ("done", "undo_failed") and now - e["at"] > KEEP_SECONDS:
            e["status"] = "expired"
            changed = True
        if e.get("snap") and (e["status"] in ("expired", "undone") or now - e["at"] > KEEP_SECONDS):
            _remove_snap(e["id"])
            e["snap"] = False
            changed = True
    if len(rows) > MAX_ENTRIES:
        for e in rows[:len(rows) - MAX_ENTRIES]:
            if e.get("snap"):
                _remove_snap(e["id"])
        del rows[:len(rows) - MAX_ENTRIES]
    ids = {e["id"] for e in rows}
    if any(e.get("undo_of") and e["undo_of"] not in ids for e in rows):   # 原条目被挤掉 / 过了 30 天：它的撤销记录也不留
        rows[:] = [e for e in rows if not e.get("undo_of") or e["undo_of"] in ids]
    if now - _orphan_at[0] > 600:
        _orphan_at[0] = now
        try:
            names = os.listdir(_snap_dir())
        except OSError:
            names = []
        keep = {e["id"] for e in rows if e.get("snap")}
        for n in names:
            if n.endswith(".json") and n[:-5] not in keep:
                _remove_snap(n[:-5])
    return changed or len(rows) != n0


def _write_snap(eid, snap):
    """留底写成单独的文件（0600）；太大 / 写不了返回原因（这条就不能撤销），成功返回 ""。"""
    try:
        raw = json.dumps(snap, ensure_ascii=False)
    except (TypeError, ValueError):
        return "留底内容格式不对"
    if len(raw.encode("utf-8")) > SNAP_MAX:
        return "改动太大，没有留底"
    try:
        os.makedirs(_snap_dir(), exist_ok=True)
        os.chmod(_snap_dir(), 0o700)
        _util.atomic_write_json(_snap_path(eid), snap, mode=0o600)
    except Exception as e:
        print("[journal] 留底写不了：%r" % e, flush=True)
        return "留底没写上"
    return ""


def _read_snap(eid):
    try:
        with open(_snap_path(eid), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _new_id(rows):
    have = {e["id"] for e in rows}
    while True:
        i = "a-" + secrets.token_hex(6)
        if i not in have:
            return i


# ---------------------------------------------------------------- 记一条
def caller_name(caller):
    """调用方 -> 显示名：Agent 显示名 / 联动「规则名」/ 你。"""
    kind, _, cid = str(caller).partition(":")
    if kind == "agent":
        try:
            from wbcore import chat as _chat
            return _text(_chat.agent_name(cid), 40)
        except Exception:
            return cid
    if kind == "rule":
        try:
            from wbcore.plugins import rules as _rules
            r = _rules.get_rule(cid)
            return _text("联动「%s」" % (r["name"] if r else cid), 40)
        except Exception:
            return "联动规则"
    if caller in ("user", "core"):
        return "你"
    return _text(caller, 40)


def _clean_ref(ref):
    ref = ref if isinstance(ref, dict) else {}
    t = ref.get("type") if isinstance(ref.get("type"), str) and REF_TYPE_RE.fullmatch(ref.get("type") or "") else ""
    url = ref.get("url") if isinstance(ref.get("url"), str) else ""
    try:
        from wbcore.plugins import packs as _ext
        url = url if _ext.same_origin_url(url) and len(url) <= 300 else ""
    except Exception:
        url = ""
    return {"type": t, "id": _text(ref.get("id"), 80), "name": _text(ref.get("name"), NAME_MAX), "url": url}


def _clean_undo(undo):
    if undo is None:
        return None
    try:
        raw = json.dumps(undo, ensure_ascii=False)
    except (TypeError, ValueError):
        return None
    if not isinstance(undo, dict) or len(raw) > UNDO_MAX:
        return None
    return json.loads(raw)


def record(caller, cap, info=None, has_hook=False, now=None):
    """记一条（能力注册表在 handler 成功返回后调）。info 是 ctx.journal() 给的 dict 或 None。
    -> 条目 id；出任何错都只打日志、返回 None（记录失败绝不影响能力调用本身）。"""
    try:
        return _record(caller, cap, info, has_hook, now)
    except Exception as e:
        name = cap.get("name") if isinstance(cap, dict) else cap
        print("[journal] 记录失败（能力调用不受影响）：%s %r" % (str(name)[:64], e), flush=True)
        return None


def mark_late(eid, status="done_late"):
    """标注能力超时后才完成；旁路字段不改变撤销状态 status 的既有枚举和逻辑。"""
    if status != "done_late":
        return False
    changed, by = False, ""
    with _Tx() as rows:
        e = next((x for x in rows if x.get("id") == eid), None)
        if e and e.get("status") == "done":
            e["late_status"] = status
            by = e.get("agent") or ""
            changed = True
    if changed:
        _changes.bump("agent_action", eid, by=by)
    return changed


def _record(caller, cap, info, has_hook, now):
    info = info if isinstance(info, dict) else {}
    cap_name = cap["name"] if isinstance(cap, dict) else str(cap)
    provider = cap.get("provider", "") if isinstance(cap, dict) else ""
    label = (cap.get("label") if isinstance(cap, dict) else "") or cap_name
    undo = _clean_undo(info.get("undo"))
    reason = _text(info.get("reason"), REASON_MAX)
    if not has_hook:
        reason = reason or "这个操作不支持撤销"
    elif undo is None and not reason:
        reason = "提供方没留撤销信息"
    summary = _text(info.get("summary"), SUMMARY_MAX) or _text("调用了「%s」（%s）" % (label, cap_name), SUMMARY_MAX)
    at = int(_now() if now is None else now)
    e = {"id": "", "at": at, "caller": _text(caller, 80), "agent": caller_name(caller), "cap": cap_name[:64],
         "provider": _text(provider, 80), "ref": _clean_ref(info.get("ref")), "summary": summary,
         "undo": undo if not reason else None, "snap": False, "undoable": not reason, "reason": reason,
         "status": "done", "undone_at": 0}
    if info.get("undo_of"):
        e["undo_of"] = _text(info.get("undo_of"), 20)
    with _Tx() as rows:
        e["id"] = _new_id(rows)
        if e["undoable"] and info.get("snap") is not None:
            why = _write_snap(e["id"], info["snap"])
            if why:
                e.update(undoable=False, reason=why, undo=None)
            else:
                e["snap"] = True
        rows.append(e)
    # 操作记录只广播 agent_action；对象域由能力注册表统一广播，避免 todo/calendar 重复。
    by = e["agent"] if e["caller"].startswith(("agent:", "rule:")) else ""
    _changes.bump("agent_action", e["id"], by=by)
    return e["id"]


# ---------------------------------------------------------------- 列表
def _can_undo(e, now):
    """-> (能不能撤, 原因)。"""
    if e.get("undo_of") or e["caller"] in ("user", "core"):
        return False, "这是一次撤销"
    if e["status"] == "undone":
        return False, "已经撤销过了"
    if e["status"] == "expired" or now - e["at"] > KEEP_SECONDS:
        return False, "超过 %d 天，只能看、不能撤销" % KEEP_DAYS
    if not e.get("undoable"):
        return False, e.get("reason") or "这个操作不支持撤销"
    if e["status"] == "undo_failed" and int(e.get("fail_code") or 0) < 500:
        return False, e.get("fail_msg") or "撤销没成"
    if e["id"] in _busy:
        return False, "正在撤销"
    cap = _caps.get(e["cap"])
    if not cap or not cap.get("undo"):
        return False, "提供它的插件已经不在了，撤销不了"
    if not _caps.provider_enabled(cap["provider"]):
        return False, "「%s」停用了，启用后才能撤销" % _caps.provider_name(cap["provider"])
    return True, ""


def public(e, now=None):
    now = _now() if now is None else now
    ok, why = _can_undo(e, now)
    kind = str(e["caller"]).partition(":")[0]
    out = {"id": e["id"], "at": e["at"], "when": _util.when_text(e["at"], now), "caller": e["caller"],
           "caller_kind": kind if kind in ("agent", "rule") else "user", "agent": e.get("agent") or "",
           "cap": e["cap"], "provider": e.get("provider") or "", "ref": e.get("ref") or {}, "summary": e["summary"],
           "status": e["status"], "status_text": STATUS_TEXT.get(e["status"], ""), "undone_at": int(e.get("undone_at") or 0),
           "undone_when": _util.when_text(e.get("undone_at") or 0, now),
           "can_undo": ok, "reason": why}
    late_status = e.get("late_status") if e.get("late_status") == "done_late" else ""
    if late_status:
        out["late_status"] = late_status
    if e["status"] == "done" and now - e["at"] > KEEP_SECONDS:
        out.update(status="expired", status_text=STATUS_TEXT["expired"])
    elif late_status and e["status"] == "done":
        out["status_text"] = "执行较慢，已在后台完成"
    if e.get("undo_of"):
        out["undo_of"] = e["undo_of"]
    if e["status"] == "undo_failed":
        out["fail_msg"] = e.get("fail_msg") or ""
    return out


def _all():
    """全部记录（旧的在前）。读的时候也整理一遍（过了 30 天的删掉等），有变化才写回。"""
    with _lock:
        with _util.FileLock(state_path("data", "agent_actions.lock")):
            rows = _load()
            if _tidy(rows):
                try:
                    _save(rows)
                except Exception as e:
                    print("[journal] 整理后写回失败：%r" % e, flush=True)
            return rows


def listing(limit=30, before="", fold=True):
    """GET /api/agent-actions：新的在前；before = 上一页最后一条的 id（翻页）。
    fold（默认）：撤销记录（undo_of）不单独占一行——原条目已经是「已撤销」+ 撤销时间。
    另给 total（全部条数，折叠后）和 undoable（其中还能撤销的条数，「清空」的确认窗要说）。"""
    rows = _all()
    rows.reverse()
    if fold:
        rows = [e for e in rows if not e.get("undo_of")]
    now = _now()
    total, n_undo = len(rows), sum(1 for e in rows if _can_undo(e, now)[0])
    if before:
        idx = next((i for i, e in enumerate(rows) if e["id"] == before), None)
        rows = rows[idx + 1:] if idx is not None else []
    page = rows[:limit]
    return {"ok": True, "items": [public(e, now) for e in page], "more": len(rows) > limit,
            "next": page[-1]["id"] if page and len(rows) > limit else "", "keep_days": KEEP_DAYS,
            "drop_days": DROP_DAYS, "max": MAX_ENTRIES, "total": total, "undoable": n_undo}


def api_list(q):
    """q：parse_qs 的结果。limit 1–100（默认 30），before 是条目 id。参数不对 400。"""
    lim = (q.get("limit") or [""])[0]
    before = (q.get("before") or [""])[0]
    if lim and not re.fullmatch(r"[0-9]{1,3}", lim):
        return 400, {"ok": False, "msg": "limit 要是 1–%d 的数字" % LIST_MAX}
    limit = max(1, min(LIST_MAX, int(lim or 30)))
    if before and not ID_RE.fullmatch(before):
        return 400, {"ok": False, "msg": "before 要是记录 id"}
    return 200, listing(limit, before)


def home_card():
    """首页卡片「Agent 最近做了什么」（docs/PLUGIN_DEV.md §18 的 list）：最近 5 条 Agent / 联动做的事，点哪条都打开弹窗。"""
    rows = [e for e in reversed(_all()) if str(e["caller"]).startswith(("agent:", "rule:"))]
    now = _now()
    items = []
    for e in rows[:HOME_N]:
        p = public(e, now)
        badge = p["status_text"] or ("可撤销" if p["can_undo"] else "")
        items.append({"title": p["summary"], "sub": "%s · %s" % (p["agent"] or p["caller"], p["when"] or "—"),
                      "url": "/?aa=" + e["id"], "badge": badge})
    n_undo = sum(1 for e in rows if _can_undo(e, now)[0])
    return {"type": "list", "items": items, "empty": EMPTY_TEXT,
            "note": ("%d 条可撤销" % n_undo) if n_undo else ""}


# ---------------------------------------------------------------- 撤销
def undo(eid):
    """POST /api/agent-actions/undo {id}：执行撤销 -> (状态码, dict)。从不抛异常。
    200 成功；404 没有这条；409 已撤销 / 正在撤销 / 不能撤 / 对象后来被改过（钩子给人话）；410 对象不在了。"""
    eid = str(eid or "")
    if not ID_RE.fullmatch(eid):
        return 400, {"ok": False, "msg": "id 要是记录 id"}
    with _lock:
        e = next((x for x in _all() if x["id"] == eid), None)
        if not e:
            return 404, {"ok": False, "msg": "没有这条记录（可能已经超过保留条数被清掉了）"}
        if eid in _busy:
            return 409, {"ok": False, "msg": "这条正在撤销，稍等"}
        ok, why = _can_undo(e, _now())
        if not ok:
            return 409, {"ok": False, "msg": why}
        _busy.add(eid)
    try:
        cap = _caps.get(e["cap"])
        entry = {"id": e["id"], "at": e["at"], "cap": e["cap"], "caller": e["caller"], "ref": dict(e.get("ref") or {}),
                 "undo": json.loads(json.dumps(e.get("undo"))), "snap": _read_snap(eid) if e.get("snap") else None}
        if e.get("snap") and entry["snap"] is None:
            code, out = 410, {"ok": False, "msg": "留底找不到了，撤销不了"}
        else:
            code, out = _run_hook(cap, entry)
        msg = _text(out.get("msg"), 200) or ("已撤销" if code == 200 else "撤销没成")
        mark_error = False
        try:
            with _Tx() as rows:
                cur = next((x for x in rows if x["id"] == eid), None)
                if cur is not None and cur["status"] == "undone":   # 别的进程刚撤完（多进程部署时的兜底）：不覆盖
                    code, msg = (409, "已经撤销过了") if code != 200 else (code, msg)
                elif cur is not None:
                    if code == 200:
                        cur.update(status="undone", undone_at=int(_now()))
                        cur.pop("fail_code", None)
                        cur.pop("fail_msg", None)
                    else:
                        cur.update(status="undo_failed", fail_code=int(code), fail_msg=_text(msg, REASON_MAX))
        except Exception as ex:
            if code != 200:
                raise
            mark_error = True
            print("[journal] 撤销 %s 已执行，但记录状态写入失败：%r" % (eid, ex), flush=True)
            msg = "已撤销，但记录没写上" if msg == "已撤销" else _text(msg, 150) + "；已撤销，但记录没写上"
        if code == 200:
            record("user", cap or {"name": e["cap"], "provider": e.get("provider") or ""},
                   {"ref": e.get("ref"), "summary": "撤销：" + e["summary"], "undo_of": eid,
                    "reason": "这是一次撤销"}, has_hook=False)
            ref = e.get("ref") or {}
            if ref.get("type"):
                _changes.bump_many(_caps.change_types(cap or {"name": e["cap"], "provider": e.get("provider") or ""},
                                                       ref.get("type")), ref.get("id") or "")
        else:
            print("[journal] 撤销 %s（%s）没成：%s %s" % (eid, e["cap"], code, msg[:120]), flush=True)
            _changes.bump("agent_action", eid)   # 这条标成「撤销没成」，别的页面上的卡片也跟着变
        with _lock:
            _busy.discard(eid)
        out = dict(out, ok=code == 200, msg=msg)
        out["item"] = next((public(x) for x in _all() if x["id"] == eid), None)
        if mark_error and out["item"]:
            out["item"].update(status="undone", status_text="已撤销，但记录没写上", undone_at=int(_now()),
                               undone_when=_util.when_text(int(_now())), can_undo=False, reason="")
        return code, out
    except Exception as ex:
        print("[journal] 撤销 %s 出错：%r" % (eid, ex), flush=True)
        return 500, {"ok": False, "msg": "撤销出错了，稍后再试"}
    finally:
        with _lock:
            _busy.discard(eid)


def _run_hook(cap, entry):
    if not cap or not cap.get("undo"):
        return 409, {"ok": False, "msg": "提供它的插件已经不在了，撤销不了"}
    ctx = _caps.Ctx("user", cap)
    try:
        res = cap["undo"](entry, ctx)
    except LookupError as ex:
        return 410, {"ok": False, "msg": str(ex)[:200] or "对象已经不在了"}
    except ValueError as ex:
        return 409, {"ok": False, "msg": str(ex)[:200] or "撤销不了"}
    except PermissionError as ex:
        return 403, {"ok": False, "msg": str(ex)[:200] or "没有权限"}
    except Exception as ex:
        print("[journal] %s 的撤销钩子出错：%r" % (cap.get("name"), ex), flush=True)
        return 500, {"ok": False, "msg": "撤销出错了，稍后再试"}
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], int):
        code, body = res
    else:
        code, body = 200, res
    if not isinstance(body, dict):
        body = {}
    if code == 200 and body.get("ok") is False:
        code = 409
    return code, body


# ---------------------------------------------------------------- 删除 / 清空（2026-12-02）
def delete(eid):
    """POST /api/agent-actions/delete {id}：删一条记录（连同它的撤销记录、留底）-> (状态码, dict)。只删记录，不动对象本身。
    能不能撤销都能删（还能撤销的由页面先弹确认「删掉后这条就不能撤销了」）；正在撤销的那条 409。"""
    eid = str(eid or "")
    if not ID_RE.fullmatch(eid):
        return 400, {"ok": False, "msg": "id 要是记录 id"}
    with _Tx() as rows:
        e = next((x for x in rows if x["id"] == eid), None)
        if not e:
            return 404, {"ok": False, "msg": "没有这条记录（可能已经删掉了）"}
        if eid in _busy or (e.get("undo_of") and e["undo_of"] in _busy):
            return 409, {"ok": False, "msg": "这条正在撤销，等撤销完再删"}
        gone = [x for x in rows if x["id"] == eid or x.get("undo_of") == eid]
        could = _can_undo(e, _now())[0]
        for x in gone:
            if x.get("snap"):
                _remove_snap(x["id"])
        drop = {x["id"] for x in gone}
        rows[:] = [x for x in rows if x["id"] not in drop]
    _changes.bump("agent_action", eid)
    return 200, {"ok": True, "msg": "已删除这条记录" + ("，它不能再撤销了" if could else ""), "deleted": len(gone)}


def clear():
    """POST /api/agent-actions/clear：清掉全部记录和全部留底 -> (状态码, dict)。有一条正在撤销时 409（等它撤完再清）。"""
    with _Tx() as rows:
        if _busy:
            return 409, {"ok": False, "msg": "有一条正在撤销，等撤销完再清空"}
        now = _now()
        n = sum(1 for e in rows if not e.get("undo_of"))
        n_undo = sum(1 for e in rows if _can_undo(e, now)[0])
        for e in rows:
            if e.get("snap"):
                _remove_snap(e["id"])
        del rows[:]
        try:
            names = os.listdir(_snap_dir())
        except OSError:
            names = []
        for name in names:            # 孤儿留底也一起清
            if name.endswith(".json"):
                _remove_snap(name[:-5])
    _changes.bump("agent_action", "")
    return 200, {"ok": True, "msg": ("已清空 %d 条记录" % n) if n else "已经是空的了", "deleted": n, "undoable": n_undo}


def api_delete(payload):
    if not isinstance(payload, dict) or set(payload) - {"id"}:
        return 400, {"ok": False, "msg": "格式不对：要 {id}"}
    return delete(payload.get("id"))


def api_clear(payload):
    if not isinstance(payload, dict) or payload:
        return 400, {"ok": False, "msg": "格式不对：清空不带参数（{}）"}
    return clear()


def api_undo(payload):
    if not isinstance(payload, dict) or set(payload) - {"id"}:
        return 400, {"ok": False, "msg": "格式不对：要 {id}"}
    return undo(payload.get("id"))


# ---- 跨模块引用（放文件末尾）----
from wbcore.config import state_path  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
from wbcore import changes as _changes  # noqa: E402
