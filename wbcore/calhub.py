"""日程汇总（2026-11-28）：首页日历 = 平台级「日程」。

来源 = 能力注册表（wbcore/plugins/capabilities.py）里所有名为 `calendar.source.<id>` 的能力：内核内置的工作记录提醒日期、
日历待办、自定义倒数日，加上包用 `r.capability("calendar.source.<id>", handler, label=名字, meta={"color": "#rrggbb"})` 登记的。
handler(args, ctx)：args = {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}（含两端），返回日程项列表（或 {"events": [...]}）：
    [{id, date: "YYYY-MM-DD", time?: "HH:MM", title, kind, url?, color?, notify?, desc?, done?}]
内核按日期范围汇总（直接调 handler，不经 capabilities.call，免得每 30 秒的通知检查刷审计日志）；
单个来源出错或超时（SOURCE_TIMEOUT 秒）就跳过、记日志，不影响其他来源。来源 id = 能力名去掉 calendar.source. 前缀。
Agent 看日程用汇总后的能力 calendar.list（各来源本身不单独作为 Agent 工具）。

通知：日程项带 notify 的，当天 notify_time（默认 09:00，用户设备时区，2026-12-06 前是北京时间）起由内核统一发 webpush；每项每天只发一次，
去重记录 data/calendar_notified.json（原子写 + 文件锁）。错过时间（重启、停机）当天之后补一次，过了当天不补。
开关和时间存 data/calendar_notify.json，系统设置「手机通知」卡片里改。
"""
import fcntl
import hashlib
import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta

from wbcore.plugins import capabilities as caps
from wbcore import util as _util

SOURCE_TIMEOUT = 2.0
MAX_SPAN_DAYS = 400
MAX_PER_SOURCE = 500
CHECK_EVERY = 30
DEFAULT_CONF = {"on": True, "time": "09:00"}
_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_KIND_RE = re.compile(r"[a-z][a-z0-9_-]{0,19}\Z")
_TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d\Z")
_COLOR_RE = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_lock = threading.RLock()
SOURCE_PREFIX = "calendar.source."


def kernel_source(sid, name, color=""):
    def deco(fn):
        caps.register(SOURCE_PREFIX + sid, fn, caps.CORE, desc="日程来源：" + name, label=name,
                      meta={"color": color}, agent=False,
                      schema={"from": {"type": "string", "max": 10}, "to": {"type": "string", "max": 10}})
        return fn
    return deco


# ---------------------------------------------------------------- 校验
def parse_range(frm, to):
    """(date, date)；不合格抛 ValueError（人话）。"""
    out = []
    for v in (frm, to):
        v = str(v or "").strip()
        try:
            d = date.fromisoformat(v)
            if d.isoformat() != v:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("日期要写成 YYYY-MM-DD（from 和 to 都要）")
        if not 1901 <= d.year <= 2099:
            raise ValueError("日期要在 1901-01-01 至 2099-12-31 之间")
        out.append(d)
    if out[0] > out[1]:
        raise ValueError("开始日期不能晚于结束日期")
    if (out[1] - out[0]).days >= MAX_SPAN_DAYS:
        raise ValueError("一次最多查 %d 天" % MAX_SPAN_DAYS)
    return out[0], out[1]


def safe_url(u):
    """只认同源相对地址：/ 开头、不是 //、没有反斜杠/空白/控制字符。其余一律丢掉。"""
    if not isinstance(u, str) or not u.startswith("/") or u.startswith("//") or len(u) > 500:
        return ""
    if "\\" in u or re.search(r"[\s\x00-\x1f\x7f]", u):
        return ""
    return u


def _text(v, n):
    return _CTRL_RE.sub(" ", str(v or "")).strip()[:n]


def _clean(raw, start, end, sid):
    if not isinstance(raw, dict):
        return None
    eid = str(raw.get("id") or "")
    if not _ID_RE.fullmatch(eid):
        return None
    ds = str(raw.get("date") or "")
    try:
        d = date.fromisoformat(ds)
        if d.isoformat() != ds:
            return None
    except (TypeError, ValueError):
        return None
    if not start <= d <= end:
        return None
    title = _text(raw.get("title"), 200)
    if not title:
        return None
    tm = str(raw.get("time") or "")
    kind = str(raw.get("kind") or "").strip().lower()
    color = str(raw.get("color") or "")
    ev = {"id": eid, "source": sid, "date": ds, "time": tm if _TIME_RE.fullmatch(tm) else "", "title": title,
          "kind": kind if _KIND_RE.fullmatch(kind) else "event", "url": safe_url(raw.get("url")),
          "color": color if _COLOR_RE.fullmatch(color) else "", "notify": raw.get("notify") is True}
    desc = _text(raw.get("desc"), 300)
    if desc:
        ev["desc"] = desc
    if isinstance(raw.get("done"), bool):
        ev["done"] = raw["done"]
    return ev


# ---------------------------------------------------------------- 汇总
def sources():
    """[(sid, name, color, fn(start, end))]：从能力注册表收集 calendar.source.*（只含提供方已启用的）；内核在前，其余按名字。"""
    out = []
    for cap in sorted(caps.all_caps(SOURCE_PREFIX), key=lambda c: c["provider"] != caps.CORE):   # 稳定排序：内核按登记顺序在前
        if not caps.provider_enabled(cap["provider"]):
            continue
        sid = cap["name"][len(SOURCE_PREFIX):]
        name = cap["label"] or caps.provider_name(cap["provider"])
        out.append((sid, name, str((cap["meta"] or {}).get("color") or ""), _adapt(cap)))
    return out


def _adapt(cap):
    def fn(start, end):
        c = caps.Ctx(caps.CORE, cap)
        res = cap["handler"]({"from": start.isoformat(), "to": end.isoformat()}, c)
        if isinstance(res, tuple) and len(res) == 2:
            if isinstance(res[0], int) and res[0] >= 300:   # 提供方报错（用户插件停用 / 出错 / 超时）：这个来源算出错
                raise RuntimeError("来源返回 %s" % res[0])
            res = res[1]
        if isinstance(res, dict):
            res = res.get("events")
        return res
    return fn


def _range(args):
    return date.fromisoformat(args["from"]), date.fromisoformat(args["to"])


def collect(start, end, timeout=None):
    """{"events": [...], "sources": [{id, name, color, ok, count, error?}]}；来源并行跑，各自限时。"""
    timeout = SOURCE_TIMEOUT if timeout is None else timeout
    srcs = sources()
    box = {}

    def run(sid, fn):
        try:
            box[sid] = ("ok", fn(start, end))
        except Exception as e:
            box[sid] = ("err", e)

    threads = []
    for sid, _n, _c, fn in srcs:
        t = threading.Thread(target=run, args=(sid, fn), daemon=True, name="cal-src-" + sid)
        t.start()
        threads.append((sid, t))
    deadline = time.monotonic() + timeout
    for _sid, t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    events, meta = [], []
    for sid, name, color, _fn in srcs:
        info = {"id": sid, "name": name, "color": color, "ok": True, "count": 0}
        res = box.get(sid)
        if res is None:
            info.update(ok=False, error="超时")
            print("[calendar] 来源 %s 超过 %.1f 秒，已跳过" % (sid, timeout), flush=True)
        elif res[0] == "err":
            info.update(ok=False, error="出错")
            print("[calendar] 来源 %s 出错：%r" % (sid, res[1]), flush=True)
        else:
            rows = res[1] if isinstance(res[1], (list, tuple)) else []
            seen = set()
            for raw in list(rows)[:MAX_PER_SOURCE]:
                ev = _clean(raw, start, end, sid)
                if ev and (ev["id"], ev["date"]) not in seen:
                    seen.add((ev["id"], ev["date"]))
                    if not ev["color"]:
                        ev["color"] = color
                    events.append(ev)
                    info["count"] += 1
        meta.append(info)
    events.sort(key=lambda e: (e["date"], e["time"] or "99:99", e["source"], e["title"]))
    return {"events": events, "sources": meta}


def api_events(q):
    """GET /api/calendar/events?from=&to= -> (状态码, dict)。"""
    try:
        start, end = parse_range((q.get("from") or [""])[0], (q.get("to") or [""])[0])
    except ValueError as e:
        return 400, {"ok": False, "msg": str(e)}
    out = collect(start, end)
    return 200, {"ok": True, "from": start.isoformat(), "to": end.isoformat(), **out}


# ---------------------------------------------------------------- 内置来源
@kernel_source("work_records", "工作记录", "#0f766e")
def _src_work_records(args, ctx):
    start, end = _range(args)
    notes_on = ext.enabled("notes")
    out = []
    for r in work_records_load():
        rd = r.get("reminder_date") or ""
        if not rd or not start.isoformat() <= rd <= end.isoformat():
            continue
        who = r.get("customer_project") or ""
        title = ("跟进：" + who) if who else ("跟进：" + (r.get("content") or "").split("\n")[0][:40])
        url = ("/?mode=notes&cat=work&id=wr-" + r["id"]) if notes_on else "/?mode=records"
        out.append({"id": "wr-" + r["id"], "date": rd, "title": title, "kind": "work", "url": url, "notify": True,
                    "desc": (r.get("next_step") or r.get("content") or "")[:300]})
    return out


@kernel_source("todos", "日历待办", "#fa5151")
def _src_todos(args, ctx):
    start, end = _range(args)
    out = []
    for t in todos_load():
        dd = t.get("due_date") or ""
        if not dd or not start.isoformat() <= dd <= end.isoformat():
            continue
        out.append({"id": "todo-" + t["id"], "date": dd, "time": t.get("due_time") or "", "title": t["title"],
                    "kind": "todo", "done": bool(t.get("done"))})   # 待办自己有到点提醒，这里不再 notify
    return out


@kernel_source("countdown", "倒数日", "#7c3aed")
def _src_countdown(args, ctx):
    start, end = _range(args)
    out = []
    for it in countdown_load().get("items") or []:
        ds = str(it.get("date") or "")
        if not start.isoformat() <= ds <= end.isoformat():
            continue
        h = hashlib.sha1(("%s|%s" % (it.get("name"), ds)).encode("utf-8")).hexdigest()[:12]
        out.append({"id": "cd-" + h, "date": ds, "title": str(it.get("name") or ""), "kind": "countdown"})
    return out


# ---------------------------------------------------------------- 通知设置
def _conf_file():
    return state_path("data", "calendar_notify.json")


def _sent_file():
    return state_path("data", "calendar_notified.json")


def _atomic_write(path, obj):
    _util.atomic_write_json(path, obj, makedirs=True)


def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except (OSError, ValueError):
        return default


def notify_conf():
    d = _read(_conf_file(), {})
    c = dict(DEFAULT_CONF)
    if isinstance(d.get("on"), bool):
        c["on"] = d["on"]
    if isinstance(d.get("time"), str) and _TIME_RE.fullmatch(d["time"]):
        c["time"] = d["time"]
    return c


def notify_conf_save(payload):
    if not isinstance(payload, dict):
        raise ValueError("格式不对")
    with _lock:
        c = notify_conf()
        if "on" in payload:
            if not isinstance(payload["on"], bool):
                raise ValueError("开关只能是 true / false")
            c["on"] = payload["on"]
        if "time" in payload:
            t = str(payload["time"] or "")
            if not _TIME_RE.fullmatch(t):
                raise ValueError("时间要写成 HH:MM（00:00–23:59）")
            c["time"] = t
        _atomic_write(_conf_file(), c)
    return c


# ---------------------------------------------------------------- 通知派发
PUSH = None    # 测试替换：fn(title, body, url, tag) ；默认 webpush.send


def _push(title, body, url, tag):
    if PUSH:
        return PUSH(title, body, url, tag)
    return webpush.send(title, body, url, tag)


def dispatch(now=None):
    """到点（或错过后当天）把今天带 notify 的日程推一次；返回这次推了几项。now 是用户设备时区的 naive datetime。
    同一个检查里还发事件 calendar.due（今天到期的 days_before=0、明天到期的 days_before=1），只在有启用的规则用它时才发，
    每项每天一次（data/calendar_emitted.json），和推送开关无关。"""
    now = now or user_now()
    conf = notify_conf()
    try:
        want_events = bool(_rules.enabled_for(DUE_EVENT))
    except Exception:
        want_events = False
    if not conf["on"] and not want_events:
        return 0
    hh, mm = (int(x) for x in conf["time"].split(":"))
    if (now.hour, now.minute) < (hh, mm):
        return 0
    today = now.date()
    with _lock:
        lockf = open(_sent_file() + ".lock", "a")
        try:
            os.chmod(_sent_file() + ".lock", 0o600)
            fcntl.flock(lockf, fcntl.LOCK_EX)
            allev = collect(today, today + timedelta(days=1))["events"] if want_events else collect(today, today)["events"]
            if want_events:
                _emit_due(today, allev)
            if not conf["on"]:
                return 0
            sent = _read(_sent_file(), {})
            done = set(sent.get(today.isoformat()) or []) if isinstance(sent.get(today.isoformat()), list) else set()
            evs = [e for e in allev if e["notify"] and e["date"] == today.isoformat()]
            new = [e for e in evs if "%s:%s" % (e["source"], e["id"]) not in done]
            if not new:
                return 0
            prefs_ok = True
            if PUSH is None:   # 系统设置里「工作台提醒」总开关关了也不推（仍记为已处理，免得打开后补发旧的）
                try:
                    prefs_ok = webpush.status().get("prefs", {}).get("notify", True) is not False
                except Exception:
                    prefs_ok = True
            if prefs_ok:
                if len(new) == 1:
                    title, body = "今日日程：" + new[0]["title"], new[0].get("desc") or ""
                else:
                    title = "今日日程 %d 项" % len(new)
                    body = "\n".join("· " + e["title"] for e in new[:8]) + ("\n…" if len(new) > 8 else "")
                url = new[0]["url"] if len(new) == 1 and new[0]["url"] else "/?mode=home"
                try:
                    _push(title, body, url, "wb-calendar-" + today.isoformat())
                except Exception as e:
                    print("[calendar] 推送出错：%r" % e, flush=True)
            done |= {"%s:%s" % (e["source"], e["id"]) for e in new}
            _atomic_write(_sent_file(), {today.isoformat(): sorted(done)})   # 只留今天：过了当天不补
            return len(new)
        finally:
            lockf.close()


# ---------------------------------------------------------------- 事件 calendar.due（联动第二期）
DUE_EVENT = "calendar.due"


def _emitted_file():
    return state_path("data", "calendar_emitted.json")


def _emit_due(today, allev):
    """在 dispatch 的锁里调；从不抛异常。联动规则建的待办（created_by=rule:…）到期不再发，免得「到期 → 建待办 → 到期」绕圈。"""
    try:
        ts = today.isoformat()
        d = _read(_emitted_file(), {})
        done = set(d.get(ts) or []) if isinstance(d.get(ts), list) else set()
        rule_todos = None
        new = []
        for e in allev:
            days = (date.fromisoformat(e["date"]) - today).days
            if days not in (0, 1):
                continue
            if e["source"] == "todos":
                if rule_todos is None:
                    rule_todos = set("todo-" + t["id"] for t in todos_load() if str(t.get("created_by") or "").startswith("rule:"))
                if e["id"] in rule_todos:
                    continue
            key = "%s:%s:%s:%d" % (e["source"], e["id"], e["date"], days)
            if key in done:
                continue
            done.add(key)
            new.append((key, days, e))
        if not new:
            return 0
        names = dict((s[0], s[1]) for s in sources())
        for key, days, e in new:
            _events.emit("core", DUE_EVENT,
                         {"id": e["id"], "source": e["source"], "source_name": names.get(e["source"], e["source"])[:40],
                          "date": e["date"], "time": e["time"], "title": e["title"], "desc": e.get("desc") or "",
                          "url": e["url"], "kind": e["kind"], "days_before": days, "notify": e["notify"],
                          "done": bool(e.get("done"))},
                         dedupe_key=key, event_id=_events.event_digest(DUE_EVENT, key, ts))
        _atomic_write(_emitted_file(), {ts: sorted(done)})   # 只留今天
        return len(new)
    except Exception as e:
        print("[calendar] 发 calendar.due 出错：%r" % (e,), flush=True)
        return 0


def _loop():
    while True:
        try:
            dispatch()
        except Exception as e:
            print("[calendar] 通知循环出错：%r" % e, flush=True)
        time.sleep(CHECK_EVERY)


_started = []


def start():
    if _started:
        return
    _started.append(1)
    threading.Thread(target=_loop, daemon=True, name="calendar-notify").start()


# ---------------------------------------------------------------- 能力 calendar.list（Agent 和插件都用它看日程）
def tool_list(params, ctx):
    today = user_date()
    frm = str(params.get("from") or today.isoformat())
    to = str(params.get("to") or "")
    if not to and _date_ok(frm):
        to = (date.fromisoformat(frm) + timedelta(days=6)).isoformat()
    try:
        start, end = parse_range(frm, to)
    except ValueError as e:
        return 400, {"ok": False, "msg": str(e)}
    out = collect(start, end)
    return 200, {"ok": True, "from": start.isoformat(), "to": end.isoformat(), "today": today.isoformat(), "timezone": user_tz_label(),
                 "events": out["events"], "sources": out["sources"]}


# ---------------------------------------------------------------- 能力 calendar.almanac（黄历宜 / 忌，2026-12-04）
ALMANAC_MAX_DAYS = 31


def almanac_brief(d):
    """某天的黄历摘要 {date, lunar, yi, ji}（d 是 date）；取法同首页日历（cncal.lunar_almanac），算不出抛异常。"""
    a = lunar_almanac(d)
    return {"date": d.isoformat(), "lunar": a["lunar"], "yi": a["yi"], "ji": a["ji"]}


def tool_almanac(params, ctx):
    today = user_date()
    frm = params.get("date") or today.isoformat()
    to = params.get("to") or frm
    if not isinstance(frm, str) or not _date_ok(frm):
        return 400, {"ok": False, "msg": "date 要是 YYYY-MM-DD 日期"}
    if not isinstance(to, str) or not _date_ok(to):
        return 400, {"ok": False, "msg": "to 要是 YYYY-MM-DD 日期"}
    start, end = date.fromisoformat(frm), date.fromisoformat(to)
    if end < start:
        return 400, {"ok": False, "msg": "to 不能早于 date"}
    n = (end - start).days + 1
    if n > ALMANAC_MAX_DAYS:
        return 400, {"ok": False, "msg": "一次最多查 %d 天" % ALMANAC_MAX_DAYS}
    try:
        days = [almanac_brief(start + timedelta(days=i)) for i in range(n)]
    except Exception as e:
        print("[calendar] 黄历没算出来：%r" % e, flush=True)
        return 500, {"ok": False, "msg": "黄历暂时算不出来"}
    return 200, {"ok": True, "today": today.isoformat(), "timezone": user_tz_label(), "days": days}

def _date_ok(s):
    try:
        return date.fromisoformat(s).isoformat() == s
    except (TypeError, ValueError):
        return False


# ---- 跨模块引用（放文件末尾，运行时才用）----
from wbcore import webpush  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.config import state_path  # noqa: E402
from wbcore.util import user_date, user_now, user_tz_label  # noqa: E402
from wbcore.work_records import work_records_load  # noqa: E402
from wbcore.todos import todos_load  # noqa: E402
from wbcore.cncal import countdown_load, lunar_almanac  # noqa: E402

caps.register("calendar.list", tool_list, caps.CORE, label="日程",
              desc="看工作台日程（工作记录的提醒日期、日历待办、倒数日和插件登记的日程），按日期范围；回答「这周有什么要跟进」用它",
              schema={"from": {"type": "string", "max": 10, "desc": "YYYY-MM-DD，可省=今天"},
                      "to": {"type": "string", "max": 10, "desc": "YYYY-MM-DD，可省=from 起 7 天；最多 400 天"}})

caps.register("calendar.almanac", tool_almanac, caps.CORE, label="黄历",
              desc="查老黄历（首页日历同一份）：某天或一段日子的农历和「宜 / 忌」，返回 days:[{date, lunar, yi:[...], ji:[...]}]；"
                   "用户问哪天适合办某事、某天宜忌，或要帮用户挑日子时用。todos.create / todos.update 改日期的返回里已经带当天 almanac，不用另查",
              schema={"date": {"type": "string", "max": 10, "desc": "YYYY-MM-DD，可省=今天（用户设备时区）"},
                      "to": {"type": "string", "max": 10, "desc": "YYYY-MM-DD，可省=只查 date 那一天；含首尾最多 31 天"}})

from wbcore.plugins import events as _events  # noqa: E402
from wbcore.plugins import rules as _rules  # noqa: E402
_events.declare(DUE_EVENT, desc="日程项到期：每天日程提醒时间（默认 9 点）起，今天到期的发一次（days_before=0），明天到期的提前发一次（days_before=1）",
                label="日程到期",
                schema={"id": {"type": "string", "max": 128, "desc": "日程项 id（同一来源里唯一）"},
                        "source": {"type": "string", "max": 64, "desc": "来源 id：work_records / todos / countdown / 插件登记的"},
                        "source_name": {"type": "string", "max": 40, "desc": "来源名"},
                        "date": {"type": "string", "max": 10, "desc": "日期 YYYY-MM-DD"},
                        "time": {"type": "string", "max": 5, "desc": "HH:MM，全天为空"},
                        "title": {"type": "string", "max": 200, "desc": "标题"},
                        "desc": {"type": "string", "max": 300, "desc": "说明"},
                        "url": {"type": "string", "max": 500, "desc": "站内地址"},
                        "kind": {"type": "string", "max": 20, "desc": "work / todo / countdown / …"},
                        "days_before": {"type": "integer", "min": 0, "max": 1, "desc": "0 = 今天到期，1 = 明天到期（提前一天）"},
                        "notify": {"type": "boolean", "desc": "来源是否要求推送"},
                        "done": {"type": "boolean", "desc": "是否已完成（待办）"}},
                sample={"id": "wr-" + "0" * 32, "source": "work_records", "source_name": "工作记录", "date": "2026-12-01",
                        "time": "", "title": "跟进：华东某客户", "desc": "下周报价", "url": "/?mode=records", "kind": "work",
                        "days_before": 1, "notify": True, "done": False})
