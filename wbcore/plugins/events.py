"""事件总线（插件互通第二期，2026-11-28）：插件和内核「发生了什么」→ 用户配的联动规则（wbcore/plugins/rules.py）→ 能力（wbcore/plugins/capabilities.py）。

声明（先声明才能发）：
    内核：events.declare("work_record.saved", schema={...}, desc="…", sample={...})
    包：  r.event("visits.added", schema={...}, desc="…", sample={...})（在 register(r) 里；provider = 包 id）
    用户插件：manifest 的 emits（启用时由 host 声明，provider = "plugin:<id>"），插件里 ctx.emit(name, payload)
发：
    events.emit("core" / "pack:<包 id>" / "plugin:<插件 id>", "visits.added", {...}, dedupe_key="v-1")
    emit 从不抛异常、不阻塞（只校验后放进有界队列），返回事件 id，被拒/被丢返回 None 并记日志。

命名：<领域>.<事件>，小写，点分 2–3 段，每段 [a-z][a-z0-9_]*，≤64 字符，全局唯一。
schema：和能力一样的写法（{字段: {type, required, max, min, enum, desc, items}}），字段类型只认
  string / integer / number / boolean / array（array 的 items 只能是 string），最多 30 个字段；payload 不认识的字段、
  缺必填、类型不对都拒绝；payload 序列化后最多 PAYLOAD_MAX 字节。

投递语义（至多一次）：
  - 一个后台工作线程 + 有界队列（QUEUE_MAX，满了丢最旧的并记日志）。每条事件带 id（ev-<16 位十六进制>，或发方给的）和时间。
  - 按事件 id 去重（最近 SEEN_MAX 个）：同一个 id 再 emit 直接丢。
  - 冷却：同一条规则对同一个 dedupe_key（没给 = 事件 id）在 cooldown 秒内只触发一次（规则里配，默认 600）。
  - 每小时上限：一条规则 1 小时内触发超过 hourly_limit 次（默认 30）就暂停这条规则（enabled=false、paused=hourly_limit），并推手机通知用户。
  - 动作通过 capabilities.call("rule:<规则 id>", …) 执行，带超时（ACTION_TIMEOUT 与能力自己的 timeout 取小）。
    5xx / 超时按退避（RETRY_DELAYS）重试最多 3 次，仍失败进死信；4xx 等不会因重试变好的直接进死信。每个动作各自独立。
  - 防环：动作执行时链路上下文跟进 handler 线程（capabilities.chain_scope），动作里再 emit 的事件深度 +1，超过 MAX_DEPTH（3）丢弃。
  - 服务重启不补发：队列、待重试、冷却和每小时计数都在内存里，重启后清空；规则、执行记录、死信、统计在磁盘上。
  - 任何一条规则或一个动作出错都只记它自己，不影响别的规则、主请求和事件来源。
审计：data/events.log（util.append_log，自带轮转）。最近 RUNS_MAX 条执行记录、死信、每条规则的统计在内存里，
  原子写到 data/rules_runs.json（页面「执行记录」读它）。
"""
import collections
import hashlib
import heapq
import json
import re
import secrets
import threading
import time

from wbcore.plugins import capabilities as _caps
from wbcore import util as _util

NAME_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,2}\Z")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,80}\Z")
FIELD_TYPES = ("string", "integer", "number", "boolean", "array")
MAX_FIELDS = 30
PAYLOAD_MAX = 8192
DEDUPE_KEY_MAX = 200
QUEUE_MAX = 1000
SEEN_MAX = 5000
MAX_DEPTH = 3
ACTION_TIMEOUT = 30.0
RETRY_DELAYS = (2.0, 10.0, 30.0)     # 最多重试 3 次；测试里改小
RUNS_MAX = 200
DEAD_MAX = 100
FLUSH_EVERY = 1.0
COOL_MAX = 20000

_lock = threading.RLock()            # 声明表
_EVENTS = {}                         # name -> {name, provider, schema, desc, label, sample}
_cv = threading.Condition(threading.Lock())   # 队列 / 重试 / 去重 / 统计
_queue = collections.deque()
_retry = []                          # heap: (到期 monotonic, 序号, job)
_seq = [0]
_seen = collections.OrderedDict()
_cool = {}                           # (rule_id, dedupe_key) -> 上次触发 time.time()
_hour = {}                           # rule_id -> deque[触发 time.time()]
_runs = collections.deque(maxlen=RUNS_MAX)
_dead = collections.deque(maxlen=DEAD_MAX)
_stats = {}                          # rule_id -> {fires, errors, last_fired, last_error_at, last_error}
_dirty = [False]
_loaded = [False]
_worker = [None]
_stop = threading.Event()
_counters = {"emitted": 0, "rejected": 0, "dropped_full": 0, "dropped_dup": 0, "dropped_depth": 0}
NOTIFY = None                        # 测试替换：fn(title, body, url, tag)；默认 webpush.send（规则被暂停时通知用户）


# ---------------------------------------------------------------- 声明
def _check_schema(name, schema):
    sc = _caps._check_schema(schema or {})
    if len(sc) > MAX_FIELDS:
        raise ValueError("事件 %s 的字段太多（最多 %d 个）" % (name, MAX_FIELDS))
    for k, spec in sc.items():
        t = spec.get("type")
        if t not in FIELD_TYPES:
            raise ValueError("事件 %s 的字段 %s：type 只能是 %s 之一" % (name, k, " / ".join(FIELD_TYPES)))
        if t == "array" and spec.get("items") not in (None, "string"):
            raise ValueError("事件 %s 的字段 %s：array 的 items 只能是 string" % (name, k))
    return sc


def declare(name, schema=None, desc="", provider="core", label="", sample=None):
    """声明一个事件。重名、写法不对 raise ValueError（不覆盖已有的）并记日志。"""
    try:
        if not isinstance(name, str) or len(name) > 64 or not NAME_RE.fullmatch(name):
            raise ValueError("事件名 %r 不合法：<领域>.<事件>，小写、点分 2–3 段，≤64 字符" % (name,))
        sc = _check_schema(name, schema)
        smp = {}
        if sample is not None:
            smp = _caps.validate(sc, sample)    # 示例本身也要过 schema（页面试运行默认用它）
        ev = {"name": name, "provider": str(provider or "core"), "schema": sc, "desc": str(desc or "")[:300],
              "label": str(label or "")[:40], "sample": smp}
        with _lock:
            old = _EVENTS.get(name)
            if old:
                raise ValueError("事件名 %s 已被「%s」声明，「%s」不能再声明" % (name, old["provider"], provider))
            _EVENTS[name] = ev
    except ValueError as e:
        print("[events] 声明失败：%s" % e, flush=True)
        raise
    return ev


def unregister_provider(provider):
    """撤掉一个提供方声明的全部事件，返回事件名。"""
    with _lock:
        names = [k for k, e in _EVENTS.items() if e["provider"] == provider]
        for k in names:
            _EVENTS.pop(k, None)
    return names


def get(name):
    with _lock:
        return _EVENTS.get(name)


def all_events():
    with _lock:
        return list(_EVENTS.values())


def public(ev):
    return {"name": ev["name"], "provider": ev["provider"], "provider_name": _caps.provider_name(ev["provider"]),
            "desc": ev["desc"], "label": ev["label"], "schema": ev["schema"], "sample": ev["sample"],
            "enabled": _caps.provider_enabled(ev["provider"])}


def api_list():
    """GET /api/events：已声明的事件和 schema（页面下拉框用）。"""
    return {"ok": True, "events": [public(e) for e in sorted(all_events(), key=lambda e: e["name"])]}


# ---------------------------------------------------------------- 审计
def _audit(what):
    _util.append_log(state_path("data", "events.log"),
                     "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(what)[:800].replace("\n", " ")))


# ---------------------------------------------------------------- emit
def _source_ok(source, provider):
    return source == _caps.provider_caller(provider)


def emit(source, name, payload=None, dedupe_key=None, event_id=None):
    """发事件 -> 事件 id；未声明、来源不对、payload 校验不过、重复、链路太深都返回 None 并记日志。从不抛异常。"""
    try:
        return _emit(source, name, payload, dedupe_key, event_id)
    except Exception as e:   # 兜底：事件来源（保存工作记录、插件定时检查…）绝不能因为总线出错而失败
        try:
            print("[events] emit 出错：%r" % (e,), flush=True)
        except Exception:
            pass
        return None


def _reject(what):
    with _cv:
        _counters["rejected"] += 1
    _audit("reject " + what)
    return None


def _emit(source, name, payload, dedupe_key, event_id):
    source, name = str(source or ""), str(name or "")[:80]
    ev = get(name)
    if not ev:
        return _reject("%s 未声明的事件 %s" % (source[:80], name))
    if not _source_ok(source, ev["provider"]):
        return _reject("%s 不能发「%s」声明的事件 %s" % (source[:80], ev["provider"], name))
    try:
        data = _caps.validate(ev["schema"], payload if payload is not None else {})
    except ValueError as e:
        return _reject("%s payload 不合格：%s" % (name, str(e)[:200]))
    raw = json.dumps(data, ensure_ascii=False, default=str)
    if len(raw.encode("utf-8")) > PAYLOAD_MAX:
        return _reject("%s payload 超过 %d 字节" % (name, PAYLOAD_MAX))
    eid = str(event_id) if event_id is not None else "ev-" + secrets.token_hex(8)
    if not ID_RE.fullmatch(eid):
        return _reject("%s 事件 id 不合法" % name)
    dk = str(dedupe_key) if dedupe_key is not None else eid
    dk = dk[:DEDUPE_KEY_MAX]
    chain = _caps.current_chain()
    depth = 0
    if isinstance(chain, dict) and chain.get("bus") is _BUS_MARK:
        depth = int(chain.get("depth") or 0) + 1
    if depth > MAX_DEPTH:
        with _cv:
            _counters["dropped_depth"] += 1
        _audit("drop-depth %s %s depth=%d rule=%s" % (name, eid, depth, chain.get("rule")))
        return None
    item = {"id": eid, "name": name, "source": source, "payload": json.loads(raw), "at": time.time(),
            "depth": depth, "dedupe_key": dk}
    dropped = None
    with _cv:
        if eid in _seen:
            _counters["dropped_dup"] += 1
            dup = True
        else:
            dup = False
            _seen[eid] = 1
            while len(_seen) > SEEN_MAX:
                _seen.popitem(last=False)
            if len(_queue) >= QUEUE_MAX:
                dropped = _queue.popleft()
                _counters["dropped_full"] += 1
            _queue.append(item)
            _counters["emitted"] += 1
            _cv.notify_all()
    if dup:
        _audit("drop-dup %s %s" % (name, eid))
        return None
    if dropped:
        _audit("drop-full 队列满（%d），丢掉最旧的 %s %s" % (QUEUE_MAX, dropped["name"], dropped["id"]))
    _audit("emit %s %s from=%s depth=%d" % (name, eid, source, depth))
    return eid


_BUS_MARK = object()   # 只有总线自己设的链路上下文才算「动作引发」


def current():
    """规则动作执行时：当前事件 {id, name, payload, depth, rule}；不在规则动作里返回 None（agent.handoff 用它带上事件内容）。"""
    chain = _caps.current_chain()
    if isinstance(chain, dict) and chain.get("bus") is _BUS_MARK:
        return chain.get("event")
    return None


# ---------------------------------------------------------------- 执行记录 / 死信 / 统计
def _runs_file():
    return state_path("data", "rules_runs.json")


def _load_runs():
    with _cv:
        if _loaded[0]:
            return
        _loaded[0] = True
    d = _util._load_json_file(_runs_file(), {})
    if not isinstance(d, dict):
        return
    with _cv:
        for r in (d.get("runs") or [])[-RUNS_MAX:] if isinstance(d.get("runs"), list) else []:
            if isinstance(r, dict):
                _runs.append(r)
        for r in (d.get("dead") or [])[-DEAD_MAX:] if isinstance(d.get("dead"), list) else []:
            if isinstance(r, dict):
                _dead.append(r)
        st = d.get("stats")
        if isinstance(st, dict):
            for k, v in st.items():
                if isinstance(k, str) and isinstance(v, dict):
                    _stats[k] = {"fires": int(v.get("fires") or 0) if isinstance(v.get("fires"), int) else 0,
                                 "errors": int(v.get("errors") or 0) if isinstance(v.get("errors"), int) else 0,
                                 "last_fired": v.get("last_fired") if isinstance(v.get("last_fired"), (int, float)) else 0,
                                 "last_error_at": v.get("last_error_at") if isinstance(v.get("last_error_at"), (int, float)) else 0,
                                 "last_error": str(v.get("last_error") or "")[:200]}


def _flush():
    with _cv:
        if not _dirty[0]:
            return
        _dirty[0] = False
        snap = {"version": 1, "runs": list(_runs), "dead": list(_dead), "stats": dict((k, dict(v)) for k, v in _stats.items())}
    try:
        _util.atomic_write_json(_runs_file(), snap, makedirs=True)
    except Exception as e:
        print("[events] 执行记录写不进：%r" % (e,), flush=True)


def _stat(rid):
    s = _stats.get(rid)
    if s is None:
        s = _stats[rid] = {"fires": 0, "errors": 0, "last_fired": 0, "last_error_at": 0, "last_error": ""}
    return s


def _record(row):
    row["at"] = round(time.time(), 3)
    with _cv:
        _runs.append(row)
        _dirty[0] = True
    from wbcore import changes as _changes   # 联动页「执行记录」跟着变（2026-12-02）
    _changes.bump("rule_run", row.get("rule") or "")


def runs():
    """最近执行记录（新的在前）、死信。"""
    _load_runs()
    with _cv:
        return {"runs": list(reversed(_runs)), "dead": list(reversed(_dead)), "counters": dict(_counters),
                "queue": len(_queue), "retrying": len(_retry)}


def stats():
    _load_runs()
    with _cv:
        return dict((k, dict(v)) for k, v in _stats.items())


def forget_rule(rid):
    """规则删了：清掉它的冷却、每小时计数和统计（执行记录保留）。"""
    with _cv:
        _hour.pop(rid, None)
        for k in [k for k in _cool if k[0] == rid]:
            _cool.pop(k, None)
        if _stats.pop(rid, None) is not None:
            _dirty[0] = True


def reset_limit(rid):
    """用户重新启用规则：每小时计数从零开始。"""
    with _cv:
        _hour.pop(rid, None)


# ---------------------------------------------------------------- 工作线程
def start():
    """起工作线程（幂等）。"""
    _load_runs()
    with _cv:
        t = _worker[0]
        if t is not None and t.is_alive():
            return t
        _stop.clear()
        t = threading.Thread(target=_loop, daemon=True, name="wb-events")
        _worker[0] = t
    t.start()
    return t


def stop(timeout=10.0):
    """让工作线程干净退出（处理完手上这一个），写盘；返回线程是否已退出。"""
    _stop.set()
    with _cv:
        _cv.notify_all()
        t = _worker[0]
    if t is not None:
        t.join(timeout)
    _flush()
    alive = bool(t is not None and t.is_alive())
    if not alive:
        with _cv:
            _worker[0] = None
    return not alive


def running():
    t = _worker[0]
    return bool(t is not None and t.is_alive())


def clear():
    """测试用：清空队列、待重试、去重、冷却、计数（不碰规则文件）。"""
    with _cv:
        _queue.clear()
        del _retry[:]
        _seen.clear()
        _cool.clear()
        _hour.clear()
        _runs.clear()
        _dead.clear()
        _stats.clear()
        for k in _counters:
            _counters[k] = 0
        _dirty[0] = True
        _loaded[0] = True


def _loop():
    last_flush = time.monotonic()
    while not _stop.is_set():
        job = ev = None
        with _cv:
            now = time.monotonic()
            if _retry and _retry[0][0] <= now:
                job = heapq.heappop(_retry)[2]
            elif _queue:
                ev = _queue.popleft()
            else:
                wait = FLUSH_EVERY
                if _retry:
                    wait = max(0.01, min(wait, _retry[0][0] - now))
                _cv.wait(wait)
        try:
            if job is not None:
                _run_action(job)
            elif ev is not None:
                _process(ev)
        except Exception as e:   # 兜底：工作线程不能死
            print("[events] 处理出错：%r" % (e,), flush=True)
        if time.monotonic() - last_flush >= FLUSH_EVERY:
            last_flush = time.monotonic()
            _flush()
    _flush()


def drain(timeout=10.0):
    """测试用：等到队列和待重试都清空、手上没有活（工作线程要在跑）。返回是否清空了。"""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with _cv:
            idle = not _queue and not _retry and not _busy[0]
        if idle:
            return True
        time.sleep(0.02)
    return False


_busy = [0]


def process_now(ev_id=None):
    """测试 / 同步场景：在当前线程处理完队列里现有的事件和已到期的重试（不起线程）。"""
    n = 0
    while True:
        with _cv:
            now = time.monotonic()
            if _retry and _retry[0][0] <= now:
                job, ev = heapq.heappop(_retry)[2], None
            elif _queue:
                job, ev = None, _queue.popleft()
            else:
                break
        if job is not None:
            _run_action(job)
        else:
            _process(ev)
        n += 1
    _flush()
    return n


def _process(ev):
    with _cv:
        _busy[0] += 1
    try:
        try:
            rules = _rules.enabled_for(ev["name"])
        except Exception as e:
            print("[events] 读规则出错：%r" % (e,), flush=True)
            rules = []
        for rule in rules:
            try:
                _fire(rule, ev)
            except Exception as e:   # 一条规则出错不影响别的规则
                print("[events] 规则 %s 出错：%r" % (rule.get("id"), e), flush=True)
                _audit("rule-error %s %s %r" % (rule.get("id"), ev["id"], e))
    finally:
        with _cv:
            _busy[0] -= 1


def _fire(rule, ev):
    rid = rule["id"]
    ok, _detail = _rules.match(rule, ev["payload"])
    if not ok:
        return
    now = time.time()
    key = (rid, ev["dedupe_key"])
    with _cv:
        last = _cool.get(key)
        if last is not None and now - last < rule["cooldown"]:
            cooling = True
        else:
            cooling = False
            dq = _hour.setdefault(rid, collections.deque())
            while dq and now - dq[0] >= 3600:
                dq.popleft()
            over = len(dq) >= rule["hourly_limit"]
            if not over:
                dq.append(now)
                _cool[key] = now
                if len(_cool) > COOL_MAX:
                    for k in [k for k, v in _cool.items() if now - v > 86400]:
                        _cool.pop(k, None)
                s = _stat(rid)
                s["fires"] += 1
                s["last_fired"] = round(now, 3)
                _dirty[0] = True
    if cooling:
        _audit("cooldown %s %s key=%s" % (rid, ev["id"], ev["dedupe_key"][:80]))
        return
    if over:
        _pause(rule, ev)
        return
    _audit("fire %s %s %s depth=%d" % (rid, ev["name"], ev["id"], ev["depth"]))
    for i, act in enumerate(rule["actions"]):
        _run_action({"rule_id": rid, "rule_name": rule["name"], "index": i, "action": act, "event": ev, "attempt": 1})


def _pause(rule, ev):
    rid = rule["id"]
    try:
        paused = _rules.pause(rid, "hourly_limit")
    except Exception as e:
        print("[events] 暂停规则 %s 出错：%r" % (rid, e), flush=True)
        paused = False
    _record({"rule": rid, "rule_name": rule["name"], "event": ev["name"], "event_id": ev["id"], "capability": "",
             "attempt": 0, "code": 0, "status": "paused",
             "msg": "1 小时内触发超过 %d 次，已暂停这条规则" % rule["hourly_limit"]})
    _audit("pause %s hourly_limit=%d" % (rid, rule["hourly_limit"]))
    if paused:
        title = "联动规则已暂停：%s" % rule["name"][:40]
        body = "1 小时内触发超过 %d 次，可能出现了循环或数据异常。到插件页「联动」检查后再启用。" % rule["hourly_limit"]

        def run():
            try:
                if NOTIFY:
                    NOTIFY(title, body, "/?mode=plugins&view=_rules", "wb-rule-" + rid)
                else:
                    from wbcore import webpush
                    webpush.send(title, body, "/?mode=plugins&view=_rules", "wb-rule-" + rid)
            except Exception as e:
                print("[events] 暂停通知没发出：%r" % (e,), flush=True)
        threading.Thread(target=run, daemon=True, name="wb-events-notify").start()


def _retryable(code):
    return code >= 500 and code != 508


def _run_action(job):
    with _cv:
        _busy[0] += 1
    try:
        _run_action_inner(job)
    finally:
        with _cv:
            _busy[0] -= 1


def _run_action_inner(job):
    rid, act, ev = job["rule_id"], job["action"], job["event"]
    name = act.get("capability") or ""
    row = {"rule": rid, "rule_name": job["rule_name"], "event": ev["name"], "event_id": ev["id"], "capability": name,
           "attempt": job["attempt"]}
    if job["attempt"] > 1:   # 重试时规则可能已被删 / 停用 / 改过：以最新的为准
        cur = _rules.get_rule(rid)
        if not cur or not cur.get("enabled") or job["index"] >= len(cur["actions"]) or cur["actions"][job["index"]] != act:
            row.update(code=0, status="cancelled", msg="规则已删除、停用或修改，不再重试")
            _record(row)
            return
    cap = _caps.get(name)
    code, out = 0, {}
    try:
        if not cap:
            code, out = 404, {"msg": "没有插件提供能力「%s」" % name}
        elif cap.get("ask"):
            code, out = 409, {"msg": "能力「%s」每次都要问你，不能放进自动规则" % name}
        elif cap["mode"] != act.get("mode") or not _rules.rule_ok(cap):
            code, out = 409, {"msg": "能力「%s」的 mode/risk 变了，规则里的授权不再有效，请重新保存规则" % name}
        else:
            args = _rules.render_args(act, ev["payload"], cap)
            chain = {"bus": _BUS_MARK, "rule": rid, "depth": ev["depth"],
                     "event": {"id": ev["id"], "name": ev["name"], "payload": ev["payload"], "depth": ev["depth"], "rule": rid,
                               "rule_name": job["rule_name"]}}
            with _caps.chain_scope(chain):
                code, out = _caps.call("rule:" + rid, name, args, timeout=ACTION_TIMEOUT)
    except ValueError as e:
        code, out = 400, {"msg": str(e)[:300]}
    except Exception as e:
        print("[events] 动作 %s 出错：%r" % (name, e), flush=True)
        code, out = 500, {"msg": "执行出错"}
    msg = str((out or {}).get("msg") or (out or {}).get("error") or "")[:300] if isinstance(out, dict) else ""
    row["code"] = code
    if 200 <= code < 300:
        row.update(status="ok", msg=msg[:200])
        _record(row)
        _audit("ok %s %s %s attempt=%d" % (rid, name, ev["id"], job["attempt"]))
        return
    if _retryable(code) and job["attempt"] <= len(RETRY_DELAYS):
        delay = RETRY_DELAYS[job["attempt"] - 1]
        row.update(status="retry", msg=(msg or "失败") + "（%g 秒后重试）" % delay)
        _record(row)
        _audit("retry %s %s %s code=%d attempt=%d" % (rid, name, ev["id"], code, job["attempt"]))
        nj = dict(job, attempt=job["attempt"] + 1)
        with _cv:
            _seq[0] += 1
            heapq.heappush(_retry, (time.monotonic() + delay, _seq[0], nj))
            _cv.notify_all()
        return
    row.update(status="dead", msg=msg or "失败")
    _record(row)
    with _cv:
        _dead.append({"at": round(time.time(), 3), "rule": rid, "rule_name": job["rule_name"], "event": ev["name"],
                      "event_id": ev["id"], "capability": name, "attempts": job["attempt"], "code": code, "msg": msg or "失败",
                      "payload": _short(ev["payload"])})
        s = _stat(rid)
        s["errors"] += 1
        s["last_error_at"] = round(time.time(), 3)
        s["last_error"] = (msg or "失败")[:200]
        _dirty[0] = True
    _audit("dead %s %s %s code=%d attempts=%d %s" % (rid, name, ev["id"], code, job["attempt"], msg[:120]))


def _short(payload):
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    return raw if len(raw) <= 1000 else raw[:1000] + "…"


def event_digest(*parts):
    """确定性的事件 id（同一件事重复 emit 会被去重）：ev-<16 位十六进制>。"""
    return "ev-" + hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


# ---- 跨模块引用（放文件末尾）----
from wbcore.config import state_path  # noqa: E402
from wbcore.plugins import rules as _rules  # noqa: E402
