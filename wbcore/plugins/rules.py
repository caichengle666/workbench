"""联动规则（插件互通第二期，2026-11-28）：当[事件]且[条件] → 做[动作]。事件总线见 wbcore/plugins/events.py。

存储：data/rules.json {"version": 1, "rules": [...]}，进程锁 + 文件锁 + 原子写；文件坏了（或里面有坏规则）先把原文件
备份成 rules.json.bad-<时间>，再当作空规则（或只留好的）。

规则字段：
  id            r-<8 位十六进制>（服务端生成）
  name          1–40 字
  enabled       true / false
  event         触发事件名（events.declare 过的）
  conditions    ≤10 条，AND：{field: 事件 schema 里的字段名（可写成 payload.字段）, op: == != > >= < <= contains in, value}
                只做简单比较，不 eval、不执行任何表达式；字段缺失时这条条件不成立（!= 也不成立）。
  actions       1–5 个：{capability: 能力名, args: {参数: 值或模板}, mode: 保存时能力的 mode}
                只能是提供方声明了 meta={"rule_action": True} 的 write、非 high 风险能力（不是 rules.* / data.* / calendar.source.*）；
                模板只认 {{payload.字段}}（单次替换，替换进去的内容不会再被当成模板），替换后按能力 schema 校验；
                字符串超过参数上限时截断。整个参数值就是一个占位且参数是数字/布尔时，按原类型替换。
  cooldown      秒，0–86400，默认 600：同一条规则对同一个 dedupe_key 冷却期内只触发一次
  hourly_limit  1–1000，默认 30：1 小时内超过就暂停这条规则并通知用户
  created_by    user / agent:<id>
  created_at / updated_at   秒
  paused        "" / "hourly_limit"（被总线自动暂停时）/ "invalid"（失效：引用的插件停用、删除或升级后不再提供，见 invalidate）
  invalid_reason  失效原因（只在 paused="invalid" 时有）；用户手动启用（插件恢复后）时清掉
授权：用户在页面上保存（或启用）规则 = 授权这条规则的动作；Agent 用能力 rules.propose 提议的规则一律 enabled=false，
  Agent 不能启用规则，也不能改用户建的规则（只能替换自己提议、还没启用的）。
接口（登录 + X-WB，POST 再查同源）：GET/POST /api/rules、GET /api/rules/runs、POST /api/rules/test、GET /api/events。
"""
import copy
import json
import os
import re
import secrets
import threading
import time

from wbcore.plugins import capabilities as _caps
from wbcore import util as _util

RULES_MAX = 200
NAME_MAX = 40
COND_MAX = 10
ACTIONS_MAX = 5
TEMPLATE_MAX = 1000
ARGS_JSON_MAX = 4000
VALUE_STR_MAX = 200
IN_MAX = 20
COOLDOWN_DEFAULT, COOLDOWN_MAX = 600, 86400
HOURLY_DEFAULT, HOURLY_MAX = 30, 1000
AGENT_PENDING_MAX = 20
TEST_PAYLOAD_MAX = 8192
OPS = ("==", "!=", ">", ">=", "<", "<=", "contains", "in")
NUM_OPS = (">", ">=", "<", "<=")
RULE_ID_RE = re.compile(r"r-[0-9a-f]{8}\Z")
FIELD_RE = re.compile(r"[a-z][a-z0-9_]{0,31}(?:\.[a-z][a-z0-9_]{0,31}){0,3}\Z")
PH_RE = re.compile(r"\{\{\s*payload\.([a-z][a-z0-9_]{0,31}(?:\.[a-z][a-z0-9_]{0,31}){0,3})\s*\}\}")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
FORBIDDEN_PREFIX = ("rules.", "data.", "calendar.source.")

_lock = threading.RLock()
_cache = {"sig": None, "rules": []}


# ---------------------------------------------------------------- 存储
def _file():
    return state_path("data", "rules.json")


def _sig(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _backup_bad(path, why):
    return _util.backup_bad(path, "rules", why, success_note="，按好的规则继续")


def _load():
    """当前规则列表（深拷贝）。文件坏了先备份再当空的；坏掉的单条规则丢掉（整份文件先备份）。"""
    path = _file()
    with _lock:
        sig = _sig(path)
        if sig is not None and sig == _cache["sig"]:
            return copy.deepcopy(_cache["rules"])
        if sig is None:
            _cache.update(sig=None, rules=[])
            return []
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            rows = d.get("rules") if isinstance(d, dict) else None
            if not isinstance(rows, list):
                raise ValueError("格式不对")
        except Exception:
            _backup_bad(path, "rules.json 读不了或格式不对")
            _cache.update(sig=sig, rules=[])
            return []
        good, bad = [], 0
        seen = set()
        for r in rows[:RULES_MAX]:
            rr = _from_disk(r)
            if rr is None or rr["id"] in seen:
                bad += 1
                continue
            seen.add(rr["id"])
            good.append(rr)
        if bad or len(rows) > RULES_MAX:
            _backup_bad(path, "rules.json 里有 %d 条规则不合格" % (bad + max(0, len(rows) - RULES_MAX)))
        _cache.update(sig=sig, rules=good)
        return copy.deepcopy(good)


def _from_disk(r):
    """磁盘上的一条规则 -> 规范形状；不合格返回 None。动作 / 条件在执行时还会按当前声明重查。"""
    if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not RULE_ID_RE.fullmatch(r["id"]):
        return None
    try:
        name = _text(r.get("name"), NAME_MAX)
        if not name or not isinstance(r.get("event"), str) or not isinstance(r.get("conditions"), list) \
                or not isinstance(r.get("actions"), list) or not r["actions"]:
            return None
        if len(r["conditions"]) > COND_MAX or len(r["actions"]) > ACTIONS_MAX:
            return None
        for c in r["conditions"]:
            if not isinstance(c, dict) or c.get("op") not in OPS or not isinstance(c.get("field"), str) \
                    or not FIELD_RE.fullmatch(c["field"]):
                return None
        for a in r["actions"]:
            if not isinstance(a, dict) or not isinstance(a.get("capability"), str) or not isinstance(a.get("args"), dict) \
                    or a.get("mode") not in _caps.MODES:
                return None
        by = r.get("created_by")
        if by != "user" and not (isinstance(by, str) and re.fullmatch(r"agent:[A-Za-z0-9_.-]{1,64}", by)):
            return None
        out = {"id": r["id"], "name": name, "enabled": r.get("enabled") is True, "event": r["event"][:80],
               "conditions": [{"field": c["field"], "op": c["op"], "value": c.get("value")} for c in r["conditions"]],
               "actions": [{"capability": a["capability"][:64], "args": a["args"], "mode": a["mode"]} for a in r["actions"]],
               "cooldown": _int_in(r.get("cooldown"), 0, COOLDOWN_MAX, COOLDOWN_DEFAULT),
               "hourly_limit": _int_in(r.get("hourly_limit"), 1, HOURLY_MAX, HOURLY_DEFAULT),
               "created_by": by, "created_at": _ts(r.get("created_at")), "updated_at": _ts(r.get("updated_at")),
               "paused": r.get("paused") if r.get("paused") in ("", "hourly_limit", "invalid") else "",
               "invalid_reason": _text(r.get("invalid_reason"), 200) if r.get("paused") == "invalid" else ""}
        return out
    except Exception:
        return None


def _int_in(v, lo, hi, default):
    if isinstance(v, bool) or not isinstance(v, int):
        return default
    return max(lo, min(hi, v))


def _ts(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else 0


def _save(rules):
    _util.atomic_write_json(_file(), {"version": 1, "rules": rules}, indent=1, makedirs=True)
    with _lock:
        _cache.update(sig=_sig(_file()), rules=copy.deepcopy(rules))
    from wbcore import changes as _changes   # 规则改了（含总线自动暂停、插件下线失效）：开着的联动页跟着变（2026-12-02）
    _changes.bump("rule")


def _Txn():
    """持锁读取；规则写调用仍在事务体内显式 _save，以保留缓存更新和广播副作用。"""
    return _util.JsonTx(_file(), _file() + ".lock", _load, _save,
                        thread_lock=_lock, save_on_exit=False)


def all_rules():
    return _load()


def get_rule(rid):
    for r in _load():
        if r["id"] == rid:
            return r
    return None


def enabled_for(event_name):
    return [r for r in _load() if r["enabled"] and r["event"] == event_name]


def pause(rid, reason):
    """总线自动暂停（每小时上限）。返回这次是否真的从启用变成了暂停。"""
    with _Txn() as rules:
        for r in rules:
            if r["id"] == rid and r["enabled"]:
                r["enabled"] = False
                r["paused"] = reason
                r["updated_at"] = int(time.time())
                _save(rules)
                return True
    return False


def invalidate(events=(), capabilities=(), reason=""):
    """插件下线（停用 / 删除 / 升级后不再提供）：引用了这些事件或动作能力的规则标「失效」并暂停（enabled=false、
    paused="invalid"、invalid_reason=原因）。插件重新启用后不自动恢复，用户在联动页手动启用。返回被标记的规则 id。"""
    evs, caps = set(events or ()), set(capabilities or ())
    if not evs and not caps:
        return []
    hit = []
    with _Txn() as rules:
        for r in rules:
            used = sorted(set([r["event"]]) & evs) + sorted(set(a["capability"] for a in r["actions"]) & caps)
            if not used:
                continue
            why = ("%s（%s）" % (reason or "提供方下线了", "、".join(used)))[:200]
            if r["paused"] == "invalid" and not r["enabled"] and r.get("invalid_reason") == why:
                continue
            r.update(enabled=False, paused="invalid", invalid_reason=why, updated_at=int(time.time()))
            hit.append(r["id"])
        if hit:
            _save(rules)
    for rid in hit:
        _events._audit("rule-invalid %s %s" % (rid, reason[:100]))
    return hit


# ---------------------------------------------------------------- 校验
def _text(v, n):
    if not isinstance(v, str):
        return ""
    return re.sub(r"\s+", " ", _CTRL_RE.sub(" ", v[:n * 4])).strip()[:n]


def _field(path):
    p = str(path or "").strip()
    if p.startswith("payload."):
        p = p[8:]
    if not FIELD_RE.fullmatch(p):
        raise ValueError("条件字段「%s」写法不对" % str(path)[:40])
    return p


def _norm_cond(c, schema, i):
    if not isinstance(c, dict):
        raise ValueError("第 %d 条条件格式不对" % i)
    field = _field(c.get("field"))
    top = field.split(".")[0]
    spec = schema.get(top)
    if spec is None:
        raise ValueError("第 %d 条条件：事件里没有字段「%s」" % (i, top))
    if "." in field:
        raise ValueError("第 %d 条条件：字段「%s」不是对象，不能再往下取" % (i, top))
    t = spec["type"]
    op = c.get("op")
    if op not in OPS:
        raise ValueError("第 %d 条条件：运算符只能是 %s" % (i, " ".join(OPS)))
    if op in NUM_OPS and t not in ("integer", "number"):
        raise ValueError("第 %d 条条件：%s 只能比较数字字段" % (i, op))
    if op == "contains" and t not in ("string", "array"):
        raise ValueError("第 %d 条条件：contains 只能用在文字或列表字段" % i)
    if op == "in" and t not in ("string", "integer", "number"):
        raise ValueError("第 %d 条条件：in 只能用在文字或数字字段" % i)
    v = c.get("value")
    try:
        if op == "in":
            if isinstance(v, str):
                v = [x.strip() for x in re.split(r"[,，\n]", v) if x.strip()]
            if not isinstance(v, list) or not 1 <= len(v) <= IN_MAX:
                raise ValueError("in 的值要是 1–%d 项的列表" % IN_MAX)
            v = [_caps._coerce("value", {"type": t, "max": VALUE_STR_MAX}, x) for x in v]
        elif op == "contains":
            if not isinstance(v, str) or not v or len(v) > VALUE_STR_MAX:
                raise ValueError("contains 的值要是 1–%d 字的文字" % VALUE_STR_MAX)
        else:
            if v is None or isinstance(v, (list, dict)):
                raise ValueError("要填一个值")
            vt = "string" if t == "array" else t
            v = _caps._coerce("value", {"type": vt, "max": VALUE_STR_MAX}, v)
    except ValueError as e:
        raise ValueError("第 %d 条条件（%s）：%s" % (i, top, str(e).replace("value ", "值")))
    return {"field": field, "op": op, "value": v}


def check_template(s, schema, where):
    """模板只认 {{payload.字段}}；别的 {{…}} / 落单的 {{ 或 }} 一律拒绝；字段要在事件 schema 里。"""
    if len(s) > TEMPLATE_MAX:
        raise ValueError("%s 太长（模板最多 %d 字）" % (where, TEMPLATE_MAX))
    for m in PH_RE.finditer(s):
        top = m.group(1).split(".")[0]
        if top not in schema:
            raise ValueError("%s：事件里没有字段「%s」" % (where, top))
        if "." in m.group(1):
            raise ValueError("%s：字段「%s」不是对象，不能再往下取" % (where, top))
    rest = PH_RE.sub("", s)
    if "{{" in rest or "}}" in rest:
        raise ValueError("%s：占位只支持 {{payload.字段}}，不能写别的表达式" % where)


def rule_ok(c):
    """规则能用的动作：提供方登记时声明了 meta={"rule_action": True}（handler 能处理 caller=rule:<id>、ctx.agent 为空的调用），
    write、非 high、没有 ask=、不是 rules.* / data.* / calendar.source.*。"""
    return bool(c and c["mode"] == "write" and c["risk"] == "normal" and not c.get("ask")
                and (c.get("meta") or {}).get("rule_action") is True
                and not c["name"].startswith(FORBIDDEN_PREFIX))


def action_caps():
    return [c for c in sorted(_caps.all_caps(), key=lambda c: c["name"]) if rule_ok(c)]


def _norm_action(a, schema, i):
    if not isinstance(a, dict):
        raise ValueError("第 %d 个动作格式不对" % i)
    name = a.get("capability")
    cap = _caps.get(name) if isinstance(name, str) else None
    if not cap:
        raise ValueError("第 %d 个动作：没有能力「%s」" % (i, str(name)[:64]))
    if name.startswith(FORBIDDEN_PREFIX):
        raise ValueError("第 %d 个动作：「%s」不能当联动动作" % (i, name))
    if cap["mode"] != "write":
        raise ValueError("第 %d 个动作：「%s」是只读能力，做不了事，不能当动作" % (i, name))
    if cap["risk"] != "normal":
        raise ValueError("第 %d 个动作：「%s」是高风险能力（每次都要你确认），不能放进自动联动" % (i, name))
    if cap.get("ask"):
        raise ValueError("第 %d 个动作：「%s」每次都要问你，不能放进自动规则" % (i, name))
    if not rule_ok(cap):
        raise ValueError("第 %d 个动作：「%s」没有声明可以被联动规则调用" % (i, name))
    args = a.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("第 %d 个动作：参数要是对象" % i)
    cs = cap["schema"]
    out = {}
    for k, v in args.items():
        if k not in cs:
            raise ValueError("第 %d 个动作（%s）：不认识的参数 %s" % (i, name, str(k)[:32]))
        if v is None or (isinstance(v, str) and v == ""):
            continue
        where = "第 %d 个动作（%s）的参数 %s" % (i, name, k)
        if isinstance(v, str):
            check_template(v, schema, where)
            if not PH_RE.search(v):
                try:
                    v = _caps._coerce(k, cs[k], v)
                except ValueError as e:
                    raise ValueError("%s：%s" % (where, e))
        elif isinstance(v, (bool, int, float)):
            try:
                v = _caps._coerce(k, cs[k], v)
            except ValueError as e:
                raise ValueError("%s：%s" % (where, e))
        else:
            raise ValueError("%s 只能是文字、数字或 true/false" % where)
        out[k] = v
    for k, spec in cs.items():
        if spec.get("required") and k not in out:
            raise ValueError("第 %d 个动作（%s）：参数 %s 必填" % (i, name, k))
    if len(json.dumps(out, ensure_ascii=False)) > ARGS_JSON_MAX:
        raise ValueError("第 %d 个动作的参数太长（最多 %d 字）" % (i, ARGS_JSON_MAX))
    return {"capability": name, "args": out, "mode": cap["mode"]}


def normalize(raw):
    """用户 / Agent 给的规则草稿 -> 规范字段（不含 id、来源、时间）；不合格 raise ValueError（人话）。"""
    if not isinstance(raw, dict):
        raise ValueError("规则格式不对")
    if len(json.dumps(raw, ensure_ascii=False, default=str)) > 32768:
        raise ValueError("规则太大")
    name = _text(raw.get("name"), NAME_MAX + 1)
    if not name:
        raise ValueError("请给规则起个名字（1–%d 字）" % NAME_MAX)
    if len(name) > NAME_MAX:
        raise ValueError("名字最多 %d 字" % NAME_MAX)
    evn = raw.get("event")
    ev = _events.get(evn) if isinstance(evn, str) else None
    if not ev:
        raise ValueError("请选一个触发事件（没有事件「%s」）" % str(evn or "")[:64])
    schema = ev["schema"]
    conds = raw.get("conditions") or []
    if not isinstance(conds, list):
        raise ValueError("条件要是列表")
    if len(conds) > COND_MAX:
        raise ValueError("条件最多 %d 条" % COND_MAX)
    acts = raw.get("actions")
    if not isinstance(acts, list) or not acts:
        raise ValueError("至少要有一个动作")
    if len(acts) > ACTIONS_MAX:
        raise ValueError("动作最多 %d 个" % ACTIONS_MAX)
    out = {"name": name, "event": evn,
           "conditions": [_norm_cond(c, schema, i + 1) for i, c in enumerate(conds)],
           "actions": [_norm_action(a, schema, i + 1) for i, a in enumerate(acts)]}
    for key, lo, hi, df, label in (("cooldown", 0, COOLDOWN_MAX, COOLDOWN_DEFAULT, "冷却时间（秒）"),
                                   ("hourly_limit", 1, HOURLY_MAX, HOURLY_DEFAULT, "每小时上限")):
        v = raw.get(key, df)
        if v is None or v == "":
            v = df
        if isinstance(v, str) and re.fullmatch(r"\d{1,6}", v.strip()):
            v = int(v.strip())
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError("%s 要是 %d–%d 的整数" % (label, lo, hi))
        out[key] = v
    return out


# ---------------------------------------------------------------- 条件 / 模板（执行时）
_MISSING = object()


def _get(payload, path):
    cur = payload
    for seg in path.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return _MISSING
        cur = cur[seg]
    return _MISSING if cur is None else cur


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _eq(a, b):
    if _num(a) and _num(b):
        return float(a) == float(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return type(a) is type(b) and a == b


def _cond(c, payload):
    v = _get(payload, c["field"])
    if v is _MISSING:
        return False, "缺字段"
    op, want = c["op"], c["value"]
    try:
        if op == "==":
            return _eq(v, want), ""
        if op == "!=":
            return not _eq(v, want), ""
        if op in NUM_OPS:
            if not (_num(v) and _num(want)):
                return False, "不是数字"
            return {">": v > want, ">=": v >= want, "<": v < want, "<=": v <= want}[op], ""
        if op == "contains":
            if isinstance(v, str) and isinstance(want, str):
                return want.casefold() in v.casefold(), ""
            if isinstance(v, list):
                return any(isinstance(x, str) and x.casefold() == str(want).casefold() for x in v), ""
            return False, "类型不对"
        if op == "in":
            return isinstance(want, list) and any(_eq(v, x) for x in want), ""
    except Exception:
        return False, "比较出错"
    return False, "运算符不对"


def match(rule, payload):
    """-> (是否全部命中, [{field, op, value, actual, ok, why}])；从不抛异常。"""
    details, ok = [], True
    for c in rule.get("conditions") or []:
        try:
            hit, why = _cond(c, payload)
        except Exception:
            hit, why = False, "比较出错"
        actual = _get(payload, c.get("field", ""))
        details.append({"field": c.get("field"), "op": c.get("op"), "value": c.get("value"),
                        "actual": None if actual is _MISSING else actual, "ok": hit, "why": why})
        ok = ok and hit
    return ok, details


def _fmt(v):
    if v is _MISSING or v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return ("%.4f" % v).rstrip("0").rstrip(".")
    if isinstance(v, list):
        return "、".join(_fmt(x) for x in v)
    return str(v)


def render_value(tpl, payload, spec=None):
    if not isinstance(tpl, str):
        return tpl
    m = PH_RE.fullmatch(tpl.strip())
    if m and spec and spec.get("type") in ("integer", "number", "boolean"):
        v = _get(payload, m.group(1))
        return None if v is _MISSING else v
    out = PH_RE.sub(lambda mm: _fmt(_get(payload, mm.group(1))), tpl)   # 单次替换：替换进去的 {{…}} 不会再展开
    mx = _caps.STRING_MAX
    t = (spec or {}).get("type")
    if (t == "string" or (isinstance(t, list) and "string" in t)) and isinstance(spec.get("max"), int) and spec["max"] > 0:
        mx = spec["max"]
    if len(out) > mx:
        out = out[:max(0, mx - 1)] + "…"
    return out


def render_args(action, payload, cap=None):
    cap = cap or _caps.get(action["capability"]) or {"schema": {}}
    out = {}
    for k, v in (action.get("args") or {}).items():
        rv = render_value(v, payload, cap["schema"].get(k))
        if rv is None or rv == "":
            continue
        out[k] = rv
    return out


# ---------------------------------------------------------------- 对外
def public(r, st=None):
    d = dict(r)
    s = (st or {}).get(r["id"]) or {}
    d["stats"] = {"fires": s.get("fires", 0), "errors": s.get("errors", 0), "last_fired": s.get("last_fired", 0),
                  "last_error_at": s.get("last_error_at", 0), "last_error": s.get("last_error", "")}
    d["proposed"] = r["created_by"].startswith("agent:")
    d["agent_name"] = _agent_name(r["created_by"][6:]) if d["proposed"] else ""
    ev = _events.get(r["event"])
    d["event_ok"] = bool(ev)
    probs = []
    if not ev:
        probs.append("事件「%s」现在没人声明（插件可能停用或删除了）" % r["event"])
    for a in r["actions"]:
        c = _caps.get(a["capability"])
        if not c:
            probs.append("没有能力「%s」" % a["capability"])
        elif not _caps.provider_enabled(c["provider"]):
            probs.append("提供「%s」的插件没启用" % a["capability"])
        elif c["mode"] != a["mode"] or not rule_ok(c):
            probs.append("能力「%s」的权限变了，请重新保存" % a["capability"])
    d["problems"] = probs
    return d


def _agent_name(aid):
    try:
        return _chat.agent_name(aid)
    except Exception:
        return aid


def _agents():
    out = []
    try:
        for a in _chat.CHAT_AGENTS:
            out.append({"id": a[0], "name": a[1]})
        for g in _chat.groups_load():
            out.append({"id": g["id"], "name": "群：" + str(g.get("name") or g["id"])})
    except Exception:
        pass
    return out


def _action_public(c):
    p = _caps.public(c)
    p["choices"] = dict((c.get("meta") or {}).get("param_choices") or {})
    return p


def api_list():
    st = _events.stats()
    rules = _load()
    return {"ok": True, "rules": [public(r, st) for r in rules],
            "events": _events.api_list()["events"], "actions": [_action_public(c) for c in action_caps()],
            "agents": _agents(), "templates": TEMPLATES,
            "limits": {"rules": RULES_MAX, "name": NAME_MAX, "conditions": COND_MAX, "actions": ACTIONS_MAX,
                       "template": TEMPLATE_MAX, "cooldown_max": COOLDOWN_MAX, "hourly_max": HOURLY_MAX,
                       "cooldown_default": COOLDOWN_DEFAULT, "hourly_default": HOURLY_DEFAULT, "ops": list(OPS)}}


def _new_id(rules):
    ids = set(r["id"] for r in rules)
    while True:
        rid = "r-" + secrets.token_hex(4)
        if rid not in ids:
            return rid


def create(raw, who="user"):
    """-> 新规则（规范形状）。Agent 建的一律 enabled=false。"""
    vals = normalize(raw)
    now = int(time.time())
    with _Txn() as rules:
        if len(rules) >= RULES_MAX:
            raise ValueError("规则最多 %d 条，先删掉不用的" % RULES_MAX)
        if who != "user":
            mine = sum(1 for r in rules if r["created_by"] == who and not r["enabled"])
            if mine >= AGENT_PENDING_MAX:
                raise ValueError("你提议的待启用规则已有 %d 条，等用户处理后再提" % AGENT_PENDING_MAX)
        rule = dict(vals, id=_new_id(rules), enabled=(raw.get("enabled", True) is True) if who == "user" else False,
                    created_by=who, created_at=now, updated_at=now, paused="", invalid_reason="")
        rules.append(rule)
        _save(rules)
    _events._audit("rule-create %s by=%s event=%s enabled=%s" % (rule["id"], who, rule["event"], rule["enabled"]))
    return rule


def update(rid, raw, who="user"):
    vals = normalize(raw)
    with _Txn() as rules:
        for i, r in enumerate(rules):
            if r["id"] != rid:
                continue
            if who != "user":
                if r["created_by"] != who:
                    raise PermissionError("只能改你自己提议的规则")
                if r["enabled"]:
                    raise PermissionError("这条规则用户已经启用了，不能再改；需要改请让用户在页面上改")
                en = False
            else:
                en = raw.get("enabled", r["enabled"]) is True
            nr = dict(r)
            nr.update(vals)
            nr.update(enabled=en, updated_at=int(time.time()), paused="" if en else r.get("paused", ""),
                      invalid_reason="" if en else r.get("invalid_reason", ""))
            rules[i] = nr
            _save(rules)
            break
        else:
            return None
    if en:
        _events.reset_limit(rid)
    _events._audit("rule-update %s by=%s enabled=%s" % (rid, who, en))
    return nr


def set_enabled(rid, on):
    with _Txn() as rules:
        for r in rules:
            if r["id"] == rid:
                if on:
                    for a in r["actions"]:   # 启用 = 授权：再查一遍动作还合格
                        c = _caps.get(a["capability"])
                        if not c or c["mode"] != a["mode"] or c["risk"] != "normal":
                            raise ValueError("动作「%s」现在不能用了（没有了或权限变了），请编辑后再启用" % a["capability"])
                        if c.get("ask"):
                            raise ValueError("动作「%s」每次都要问你，不能放进自动规则" % a["capability"])
                        if not rule_ok(c):
                            raise ValueError("动作「%s」现在不能用于联动了，请编辑后再启用" % a["capability"])
                    if not _events.get(r["event"]):
                        raise ValueError("触发事件「%s」现在没人声明，启用了也不会触发" % r["event"])
                r["enabled"] = bool(on)
                r["paused"] = "" if on else r.get("paused", "")
                if on:
                    r["invalid_reason"] = ""
                r["updated_at"] = int(time.time())
                _save(rules)
                out = dict(r)
                break
        else:
            return None
    if on:
        _events.reset_limit(rid)
    _events._audit("rule-%s %s" % ("enable" if on else "disable", rid))
    return out


def delete(rid):
    with _Txn() as rules:
        kept = [r for r in rules if r["id"] != rid]
        if len(kept) == len(rules):
            return False
        _save(kept)
    _events.forget_rule(rid)
    _events._audit("rule-delete %s" % rid)
    return True


def api_post(payload):
    """POST /api/rules {op: create|update|delete|enable|disable, id?, rule?} -> (状态码, dict)。"""
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "格式不对"}
    op = payload.get("op")
    rid = payload.get("id")
    try:
        if op == "create":
            rule = create(payload.get("rule"), "user")
        elif op in ("update", "delete", "enable", "disable"):
            if not isinstance(rid, str) or not RULE_ID_RE.fullmatch(rid):
                return 400, {"ok": False, "msg": "规则 id 不对"}
            if op == "update":
                rule = update(rid, payload.get("rule"), "user")
            elif op == "delete":
                rule = {"id": rid} if delete(rid) else None
            else:
                rule = set_enabled(rid, op == "enable")
            if rule is None:
                return 404, {"ok": False, "msg": "没有这条规则（可能已被删除）"}
        else:
            return 400, {"ok": False, "msg": "op 只能是 create / update / delete / enable / disable"}
    except (ValueError, PermissionError) as e:
        return 400, {"ok": False, "msg": str(e)[:300]}
    out = api_list()
    out["rule"] = rule
    return 200, out


def api_runs():
    d = _events.runs()
    return {"ok": True, "runs": d["runs"], "dead": d["dead"], "counters": d["counters"], "queue": d["queue"],
            "retrying": d["retrying"], "running": _events.running()}


def api_test(payload):
    """POST /api/rules/test {rule, payload?}：干跑——条件是否命中、动作参数渲染成什么样、过不过能力 schema；不执行、不计数。"""
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "格式不对"}
    try:
        vals = normalize(payload.get("rule"))
    except ValueError as e:
        return 400, {"ok": False, "msg": str(e)[:300]}
    ev = _events.get(vals["event"])
    sample = payload.get("payload")
    if sample is None:
        sample = ev["sample"]
    if len(json.dumps(sample, ensure_ascii=False, default=str)) > TEST_PAYLOAD_MAX:
        return 400, {"ok": False, "msg": "示例 payload 太大"}
    try:
        data = _caps.validate(ev["schema"], sample)
    except ValueError as e:
        return 400, {"ok": False, "msg": "示例 payload 不合格：%s" % str(e)[:200]}
    hit, details = match(vals, data)
    acts = []
    for a in vals["actions"]:
        cap = _caps.get(a["capability"])
        args = render_args(a, data, cap)
        row = {"capability": a["capability"], "args": args, "ok": True, "msg": ""}
        try:
            _caps.validate(cap["schema"], args)
        except ValueError as e:
            row.update(ok=False, msg=str(e)[:300])
        if not _caps.provider_enabled(cap["provider"]):
            row.update(ok=False, msg="提供这个能力的插件没启用")
        acts.append(row)
    return 200, {"ok": True, "matched": hit, "conditions": details, "actions": acts, "payload": data,
                 "note": "试运行：不执行动作、不计冷却和次数"}


# ---------------------------------------------------------------- Agent：rules.propose / rules.catalog
def tool_propose(args, ctx):
    if not ctx.agent:
        raise PermissionError("rules.propose 只给 Agent 用")
    who = "agent:" + ctx.agent
    raw = {k: args.get(k) for k in ("name", "event", "conditions", "actions", "cooldown", "hourly_limit") if args.get(k) is not None}
    rid = args.get("replace")
    if rid:
        if not RULE_ID_RE.fullmatch(rid):
            raise ValueError("replace 要是规则 id（r-xxxxxxxx）")
        old = get_rule(rid)
        r = update(rid, raw, who)
        if r is None:
            return 404, {"ok": False, "msg": "没有这条规则"}
        snap = {k: old[k] for k in UNDO_FIELDS + ("updated_at",)} if old else None
        ctx.journal("rule", r["id"], name=r["name"], summary="改了提议的联动规则「%s」" % r["name"],
                    undo={"id": r["id"], "fp": undo_fp(r)} if old else None, snap=snap, url="/?mode=plugins&view=_rules",
                    reason="" if old else "留底没取到")
    else:
        r = create(raw, who)
        ctx.journal("rule", r["id"], name=r["name"], summary="提议联动规则「%s」（未启用）" % r["name"],
                    undo={"id": r["id"], "fp": undo_fp(r)}, url="/?mode=plugins&view=_rules")
    return 200, {"ok": True, "rule": r, "msg": "已提议（未启用）：用户在插件页「联动」里点「启用」才生效。请把规则内容复述给用户。"}


# ---- 撤销 Agent 的提议（2026-12-02，wbcore/journal.py）：只撤还没启用、之后也没人改过的 ----
UNDO_FIELDS = ("name", "event", "conditions", "actions", "cooldown", "hourly_limit", "enabled", "created_by")


def undo_fp(r):
    """规则「用户看得见的内容」的指纹（不含被总线自动改的 paused / 统计）。"""
    return _util.fingerprint({k: r.get(k) for k in UNDO_FIELDS})


def undo_propose(entry, ctx):
    """撤销 rules.propose：新提议的删掉；替换过的恢复成替换前那条（留底）。已启用 / 之后被改过 409，不在了 410。"""
    u = entry["undo"]
    rid, before = u["id"], entry.get("snap")
    with _Txn() as rules:
        i = next((k for k, r in enumerate(rules) if r["id"] == rid), None)
        if i is None:
            raise LookupError("这条规则已经不在了（可能你已经删了）")
        r = rules[i]
        if r["enabled"]:
            raise ValueError("这条规则你已经启用了，没有动它；不要的话去「联动」里停用或删掉")
        if undo_fp(r) != u["fp"]:
            raise ValueError("这条规则你之后又改过，没有动它；需要的话去「联动」里自己改")
        if before:
            nr = dict(r)
            nr.update({k: copy.deepcopy(before[k]) for k in UNDO_FIELDS if k in before})
            nr.update(enabled=False, updated_at=int(time.time()))
            rules[i] = nr
        else:
            del rules[i]
        _save(rules)
    if before:
        _events._audit("rule-undo-replace %s" % rid)
        return {"ok": True, "msg": "规则「%s」已恢复成 Agent 改之前的样子" % before.get("name", "")}
    _events.forget_rule(rid)
    _events._audit("rule-undo-propose %s" % rid)
    return {"ok": True, "msg": "已删掉 Agent 提议的规则「%s」" % r["name"]}


def tool_catalog(args, ctx):
    return {"ok": True, "events": _events.api_list()["events"],
            "actions": [{"name": c["name"], "desc": c["desc"], "schema": c["schema"]} for c in action_caps()],
            "ops": list(OPS), "limits": api_list()["limits"],
            "template_syntax": "{{payload.字段}}（只能替换事件 payload 里的字段，不能写表达式）",
            "rules": [{"id": r["id"], "name": r["name"], "enabled": r["enabled"], "event": r["event"],
                       "created_by": r["created_by"]} for r in _load()]}


# ---------------------------------------------------------------- 一键模板（页面「从模板建」）
TEMPLATES = [
    {"key": "work_reminder_eve", "title": "工作记录提醒日期 → 提前一天发通知",
     "desc": "工作记录设了提醒日期的，前一天 9 点（日程提醒时间）推送到手机。",
     "rule": {"name": "工作记录提前一天提醒", "event": "calendar.due",
              "conditions": [{"field": "source", "op": "==", "value": "work_records"},
                             {"field": "days_before", "op": "==", "value": 1}],
              "actions": [{"capability": "notify.push",
                           "args": {"title": "明天要跟进：{{payload.title}}", "body": "{{payload.desc}}", "url": "{{payload.url}}"}}],
              "cooldown": 600, "hourly_limit": 30}},
    {"key": "work_record_agent", "title": "新工作记录 → 交给 Agent 整理下一步",
     "desc": "新建工作记录时，把内容交给你选的 Agent，请它整理下一步和跟进计划。",
     "rule": {"name": "新工作记录交给 Agent", "event": "work_record.saved",
              "conditions": [{"field": "created", "op": "==", "value": True}],
              "actions": [{"capability": "agent.handoff",
                           "args": {"agent": "",
                                    "text": "新的工作记录（{{payload.customer}}，{{payload.work_date}}）：请整理下一步和跟进计划，必要时用 todos.create 建待办（先复述）。"}}],
              "cooldown": 600, "hourly_limit": 30}},
]


# ---- 跨模块引用（放文件末尾）----
from wbcore.config import state_path  # noqa: E402
from wbcore.plugins import events as _events  # noqa: E402
from wbcore import chat as _chat  # noqa: E402

_caps.register("rules.propose", tool_propose, _caps.CORE, mode="write", label="联动规则", timeout=10, undo=undo_propose,
               desc="提议一条联动规则（当[事件]且[条件] → 做[动作]）；提议的规则不会启用，用户在插件页「联动」点「启用」才生效。"
                    "只在用户要你设自动联动时用，先把规则复述给用户；事件和动作清单用 rules.catalog 查",
               schema={"name": {"type": "string", "required": True, "max": NAME_MAX, "desc": "规则名，≤40 字"},
                       "event": {"type": "string", "required": True, "max": 64, "desc": "触发事件名，如 work_record.saved"},
                       "conditions": {"type": "array", "max": COND_MAX, "desc": "[{field, op, value}]，op：== != > >= < <= contains in；AND"},
                       "actions": {"type": "array", "required": True, "max": ACTIONS_MAX,
                                   "desc": "[{capability, args}]，args 里可用 {{payload.字段}} 占位"},
                       "cooldown": {"type": "integer", "min": 0, "max": COOLDOWN_MAX, "desc": "冷却秒数，默认 600"},
                       "hourly_limit": {"type": "integer", "min": 1, "max": HOURLY_MAX, "desc": "每小时上限，默认 30"},
                       "replace": {"type": "string", "max": 12, "desc": "可省：替换你自己提议、还没启用的那条（规则 id）"}})
_caps.register("rules.catalog", tool_catalog, _caps.CORE, label="联动规则",
               desc="查联动能用的事件（含 payload 字段）、动作（能力和参数）、运算符和现有规则；提议规则前先看它")
