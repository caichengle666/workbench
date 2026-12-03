"""能力注册表（2026-11-28，第一期）：插件之间、插件和 Agent 之间打通的唯一通道。

一个「能力」= 一个有名字的操作，比如 todos.create、calendar.list、notes.search、data.notes。
谁提供它（provider）由注册表记着，调用方只写能力名，不写提供方：

    code, out = capabilities.call("pack:mail", "notes.search", {"q": "报价"})

提供方登记（第一方包在 register(r) 里）：

    r.capability("notes.search", handler, mode="read", risk="normal", desc="按关键词搜随手记",
                 schema={"q": {"type": "string", "required": True, "max": 200, "desc": "关键词"}})

handler(args, ctx) -> dict（= 200）或 (状态码, dict)；参数不对 raise ValueError（= 400）。
ctx：caller（调用方）、agent（Agent 编号，非 Agent 调用为空）、who（Agent 调用时是 Agent 编号，否则同 caller）、
conv（会话）、depth（嵌套层数）、call(name, args)（以提供方身份再调别的能力）。

命名：小写，点分 2–4 段，每段 [a-z][a-z0-9_]*，全长 ≤ 64。第一段是领域（todos / calendar / notes / files / mail / mindmap…）。
约定名：
  data.<name>              只读数据快照（插件 ctx.data(name)、Agent GET /api/agent/data?name= 读的就是它），返回 {"ok", "data"}
  calendar.source.<id>     日程来源（calhub 汇总进首页日历和 calendar.list），args {"from","to"}，返回日程项列表或 {"events": [...]}

提供方（provider）：内核 "core"、第一方包 = 包 id（如 "notes"）、用户插件 = "plugin:<插件 id>"。
用户插件的能力来自 manifest 的 provides / calendar / source（wbcore/plugins/host.py 启用时登记、停用时注销），
名字必须以「<插件 id>.」开头（日程来源是 calendar.source.<插件 id>），handler 转到插件子进程执行。

权限（2026-12-02 二期改写；旧的「能力与授权」和 data/cap_grants.json 不再参与判断，文件保留不删）：
  read   谁调都行（隐私数据由提供方自己查本包的「允许 Agent 读…」开关，不归这里管）。
  write  Agent 调：ask_reason(cap) 说不用问 → 直接执行，照常记操作记录（wbcore/journal.py），用户 7 天内能撤销；
               要问 → 进待确认队列（wbcore/agent_confirm.py），返回 202，用户在工作台弹窗点「允许这一次」才执行。
               要问的：登记了 ask=（send / delete / restore / spend：对外发送、删除、恢复备份、花钱，永远每次问）、risk="high"、
               没登记撤销钩子（undo=，撤销不了）、系统设置的总开关「让 Agent 直接动手（能撤销的）」关着。
         包 / 插件（含页面插件 WB.call、用户插件 ctx.call）调**别人的** write：一律 403 cross_write（改发事件，交给联动规则或 Agent）；
         调自己的照常；调用方 user（用户本人在插件页点的）、core 照常。
  high   Agent：同上进待确认队列；user：页面先确认（confirmed=True）；其他调用方 403 needs_confirm。
  各提供方自己的口径（每天 30 条之类的限额、只能改自己建的草稿）照旧，是第二道保险。
  manifest 里 "read_only": true 的包只能登记 read 能力。

联动规则（第二期，wbcore/plugins/events.py + wbcore/plugins/rules.py）：调用方 rule:<规则 id>，只能在事件总线执行这条规则动作的链路里用
  （current_chain()["rule"] 要等于它）；用户在页面上保存规则 = 同意了它的动作，所以 write 直接执行（总开关只管 Agent）。
  链路上下文（chain_scope / current_chain）跟着 call 进 handler 线程，事件总线据此算「动作引发的再次 emit」的链路深度。

错误码：400 参数不对 · 403 cross_write（插件间写）/ needs_confirm / forbidden · 202 已进待确认队列 · 404 no_provider · 409 提供方没启用 · 500 提供方出错 · 504 超时 · 508 嵌套超过 3 层。
每次调用（含被拒的）都记进 data/plugin_calls.log。

Agent 操作记录与撤销（2026-12-02，一期，只增）：Agent（agent:）或联动规则（rule:）成功调用 write 能力后，在 handler 线程里
  记一条 wbcore/journal.py（首页「Agent 最近做了什么」）。提供方登记时可给 undo=fn(entry, ctx) -> (状态码, dict) 或 dict，
  handler 成功后调 ctx.journal(类型, id, name=, summary=, undo={撤销令牌}, snap=留底, url=, reason=) 告诉内核改了哪个对象；
  没给 undo 的照样记，标「不能撤销」。记录出错只打日志，绝不影响调用结果。
"""
import json
import re
import threading
import time
import uuid

from wbcore import util as _util

NAME_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,3}\Z")
MODES = ("read", "write")
RISKS = ("normal", "high")
ASKS = ("send", "delete", "restore", "spend")   # register(ask=)：永远每次问用户（对外发送 / 删除 / 恢复备份 / 花钱）
TYPES = ("string", "integer", "number", "boolean", "array", "object")
DEFAULT_TIMEOUT = 5.0
MAX_TIMEOUT = 120.0
MAX_DEPTH = 3
STRING_MAX = 2000      # schema 没写 max 的字符串上限
ARRAY_MAX = 100
CALLER_RE = re.compile(r"(?:agent|pack|plugin|rule):[A-Za-z0-9_.-]{1,64}\Z|user\Z|core\Z")
CORE = "core"

_lock = threading.RLock()
_CAPS = {}          # name -> dict（含 handler）
_tl = threading.local()
CONFIRM_HOOK = [None]    # wbcore/plugins/agent_tools 设成 agent_confirm.create：fn(caller, cap, args, ctx) -> (202, dict)，进待确认队列
_pending_calls = {}      # 超时后仍在执行的 handler：内部调用 id -> {box, on_late}
_pending_calls_lock = threading.RLock()


def current_chain():
    """当前线程所在的联动链路（事件总线执行规则动作时设的 dict：event、depth、rule），没有返回 None。"""
    return getattr(_tl, "chain", None)


class chain_scope(object):
    """with chain_scope({...}): 在这段代码里调 call，handler 线程能拿到同一个链路上下文。"""

    def __init__(self, chain):
        self.chain = chain

    def __enter__(self):
        self.old = getattr(_tl, "chain", None)
        _tl.chain = self.chain
        return self.chain

    def __exit__(self, *a):
        _tl.chain = self.old


# ---------------------------------------------------------------- 登记
def _check_schema(schema):
    if schema is None:
        return {}
    if not isinstance(schema, dict):
        raise ValueError("schema 要是 {参数名: {type, required, max, desc}}")
    out = {}
    for k, spec in schema.items():
        if not isinstance(k, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", k):
            raise ValueError("参数名 %r 不合法（小写字母、数字、下划线）" % (k,))
        if isinstance(spec, str):    # 简写：只给类型
            spec = {"type": spec}
        ts = spec.get("type") if isinstance(spec, dict) else None
        ts = ts if isinstance(ts, list) else [ts]
        if not ts or any(t not in TYPES for t in ts):
            raise ValueError("参数 %s 的 type 只能是 %s（或其中几个组成的列表）" % (k, "/".join(TYPES)))
        bad = set(spec) - {"type", "required", "max", "min", "enum", "desc", "items"}
        if bad:
            raise ValueError("参数 %s 有不认识的字段：%s" % (k, ", ".join(sorted(bad))))
        out[k] = dict(spec)
    return out


def register(name, handler, provider, mode="read", risk="normal", schema=None, desc="", timeout=None,
             label="", meta=None, agent=True, read_only=False, undo=None, ask=None, ask_if=None):
    """登记一个能力。重名、写法不对都 raise ValueError（不覆盖已有的），并记日志。
    undo（2026-12-02，可选，只给 write）：撤销钩子 fn(entry, ctx) -> (状态码, dict) 或 dict，见 wbcore/journal.py。
    ask（2026-12-02 二期，可选，只给 write）：send / delete / restore / spend——这类操作 Agent 每次调都要用户确认，不看撤销钩子和总开关。
    ask_if（2026-12-03，可选，只给 write，第一方用）：fn(args) -> None 或 send / delete / restore / spend——同一个能力按参数决定
      这一次要不要每次问（如 mail.trash：IMAP 移到垃圾箱能撤销、直接做；cloud-mail 只有永久删除，每次问）。在校验完参数、
      Agent 发起且没确认过时调；返回 None 走原来的判断（撤销钩子 / 总开关），出错按「要问」处理（宁可多问）。"""
    try:
        if not isinstance(name, str) or len(name) > 64 or not NAME_RE.fullmatch(name):
            raise ValueError("能力名 %r 不合法：小写、点分 2–4 段（如 todos.create），≤64 字符" % (name,))
        if not callable(handler):
            raise ValueError("能力 %s 的 handler 要是函数" % name)
        if undo is not None and (not callable(undo) or mode != "write"):
            raise ValueError("能力 %s 的 undo 要是函数，而且只有 write 能力能登记撤销" % name)
        if mode not in MODES:
            raise ValueError("能力 %s 的 mode 只能是 read / write" % name)
        if ask is not None and (ask not in ASKS or mode != "write"):
            raise ValueError("能力 %s 的 ask 只能是 %s，而且只给 write 能力" % (name, " / ".join(ASKS)))
        if ask_if is not None and (not callable(ask_if) or mode != "write"):
            raise ValueError("能力 %s 的 ask_if 要是函数，而且只给 write 能力" % name)
        risk = risk or "normal"
        if risk not in RISKS:
            raise ValueError("能力 %s 的 risk 只能是 normal / high" % name)
        if read_only and mode != "read":
            raise ValueError("「%s」是只读插件，只能登记 read 能力（%s）" % (provider, name))
        if name.startswith("data.") and mode != "read":
            raise ValueError("data.* 是只读数据，mode 只能是 read")
        t = DEFAULT_TIMEOUT if timeout is None else float(timeout)
        if not 0 < t <= MAX_TIMEOUT:
            raise ValueError("能力 %s 的 timeout 要在 0–%d 秒" % (name, MAX_TIMEOUT))
        cap = {"name": name, "provider": str(provider), "mode": mode, "risk": risk, "schema": _check_schema(schema),
               "desc": str(desc or "")[:300], "timeout": t, "label": str(label or "")[:40],
               "meta": dict(meta or {}), "agent": bool(agent), "handler": handler, "undo": undo, "ask": ask,
               "ask_if": ask_if}
        with _lock:
            old = _CAPS.get(name)
            if old:
                raise ValueError("能力名 %s 已被「%s」登记，「%s」不能再登记同名能力" % (name, old["provider"], provider))
            _CAPS[name] = cap
    except ValueError as e:
        print("[capabilities] 登记失败：%s" % e, flush=True)
        raise
    return cap


def unregister_provider(provider):
    """撤掉一个提供方登记的全部能力（包加载到一半出错、用户插件停用/删除）。返回撤掉的能力名。"""
    with _lock:
        names = [k for k, c in _CAPS.items() if c["provider"] == provider]
        for k in names:
            _CAPS.pop(k, None)
    return names


def get(name):
    with _lock:
        return _CAPS.get(name)


def all_caps(prefix=""):
    """按登记顺序。"""
    with _lock:
        return [c for k, c in _CAPS.items() if k.startswith(prefix)]


def provider_caller(provider):
    """提供方以自己身份调用时的 caller 名。"""
    if provider == CORE or str(provider).startswith("plugin:"):
        return provider
    return "pack:" + provider


def provider_enabled(provider):
    if provider == CORE:
        return True
    if str(provider).startswith("plugin:"):
        try:
            return host.plugin_status(provider[7:]) == "on"
        except Exception:
            return False
    try:
        return ext.enabled(provider)
    except Exception:
        return False


def provider_name(provider):
    if provider == CORE:
        return "工作台内核"
    if str(provider).startswith("plugin:"):
        return host.plugin_name(provider[7:]) or provider[7:]
    try:
        return str((ext.PACKS[provider].get("manifest") or {}).get("name") or provider)[:40]
    except Exception:
        return provider


def public(cap):
    """不含 handler 的描述（给接口、Agent 工具清单、插件页）。"""
    return {"name": cap["name"], "provider": cap["provider"], "provider_name": provider_name(cap["provider"]),
            "mode": cap["mode"], "risk": cap["risk"], "desc": cap["desc"], "schema": cap["schema"],
            "label": cap["label"], "agent": cap["agent"], "timeout": cap["timeout"],
            "rule_action": (cap.get("meta") or {}).get("rule_action") is True,
            "undoable": cap["mode"] == "write" and bool(cap.get("undo")), "ask": cap.get("ask") or "",
            "ask_if": bool(cap.get("ask_if")), "self_caller": provider_caller(cap["provider"]),
            "enabled": provider_enabled(cap["provider"])}


# ---------------------------------------------------------------- 参数校验
def _coerce(k, spec, v):
    if isinstance(spec["type"], list):   # 几种类型都行：按顺序试，第一个通过的算
        err = None
        for t in spec["type"]:
            try:
                return _coerce(k, dict(spec, type=t), v)
            except ValueError as e:
                err = err or e
        raise err
    t = spec["type"]
    if t == "string":
        if not isinstance(v, str):
            raise ValueError("%s 要是字符串" % k)
        mx = int(spec.get("max") or STRING_MAX)
        if len(v) > mx:
            raise ValueError("%s 太长（最多 %d 字）" % (k, mx))
    elif t in ("integer", "number"):
        if isinstance(v, bool):
            raise ValueError("%s 要是数字" % k)
        if isinstance(v, str) and re.fullmatch(r"-?\d{1,15}(\.\d{1,6})?", v.strip()):
            v = float(v.strip()) if "." in v else int(v.strip())
        if t == "integer" and isinstance(v, float) and v.is_integer():
            v = int(v)
        ok = isinstance(v, int) if t == "integer" else isinstance(v, (int, float))
        if not ok:
            raise ValueError("%s 要是%s" % (k, "整数" if t == "integer" else "数字"))
        if spec.get("min") is not None and v < spec["min"]:
            raise ValueError("%s 不能小于 %s" % (k, spec["min"]))
        if spec.get("max") is not None and v > spec["max"]:
            raise ValueError("%s 不能大于 %s" % (k, spec["max"]))
    elif t == "boolean":
        if isinstance(v, str) and v.lower() in ("true", "false", "1", "0"):
            v = v.lower() in ("true", "1")
        elif isinstance(v, int) and not isinstance(v, bool) and v in (0, 1):
            v = bool(v)
        if not isinstance(v, bool):
            raise ValueError("%s 要是 true / false" % k)
    elif t == "array":
        if not isinstance(v, list):
            raise ValueError("%s 要是数组" % k)
        mx = int(spec.get("max") or ARRAY_MAX)
        if len(v) > mx:
            raise ValueError("%s 最多 %d 项" % (k, mx))
        it = spec.get("items")
        if it in ("string", "integer", "number", "boolean"):
            v = [_coerce("%s[%d]" % (k, i), {"type": it, "max": STRING_MAX}, x) for i, x in enumerate(v)]
    elif t == "object":
        if not isinstance(v, dict):
            raise ValueError("%s 要是对象" % k)
    if spec.get("enum") and v not in spec["enum"]:
        raise ValueError("%s 只能是 %s" % (k, " / ".join(str(x) for x in spec["enum"])))
    return v


def validate(schema, args):
    """按 schema 校验并做温和的类型转换（"20" → 20，"true" → True）；不认识的参数、缺必填、类型不对、超长都 ValueError。"""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("参数要是 JSON 对象")
    unknown = sorted(set(args) - set(schema))
    if unknown:
        raise ValueError("不认识的参数：%s（可用：%s）" % (", ".join(unknown)[:200], ", ".join(sorted(schema)) or "无"))
    out = {}
    for k, spec in schema.items():
        v = args.get(k)
        if v is None:
            if spec.get("required"):
                raise ValueError("%s 必填" % k)
            if k in args:
                out[k] = None
            continue
        if spec.get("required") and isinstance(v, str) and not v.strip():   # 必填的字符串不能是空白
            raise ValueError("%s 必填" % k)
        out[k] = _coerce(k, spec, v)
    return out


# ---------------------------------------------------------------- 要不要问用户（2026-12-02 二期）
def ask_reason(cap, args=None):
    """Agent 调这个能力要不要先问用户 -> None（直接执行）或 (类别, 人话)。
    类别：send / delete / restore / spend（登记了 ask=，或 ask_if(args) 这一次返回的）、high（risk="high"）、
    no_undo（没有撤销钩子）、switch_off（总开关关着）。args=None（工具清单）时不调 ask_if。"""
    a = cap.get("ask")
    if cap["mode"] == "write" and a in ASKS:
        return a, "%s的操作每次都要问你" % agent_confirm.ASK_LABELS[a]
    if cap["mode"] == "write" and args is not None and cap.get("ask_if"):
        try:
            a = cap["ask_if"](args)
        except Exception as e:
            print("[capabilities] %s 的 ask_if 出错，按要问处理：%r" % (cap.get("name"), e), flush=True)
            return "high", "判断这一步能不能撤销时出错，先问你"
        if a in ASKS:
            return a, "%s的操作每次都要问你" % agent_confirm.ASK_LABELS[a]
    if cap["risk"] == "high":
        return "high", "高风险操作，每次都要问你"
    if cap["mode"] != "write":
        return None
    if not cap.get("undo"):
        return "no_undo", "这一步做了撤销不了"
    if not agent_confirm.direct_on():
        return "switch_off", "你关掉了「让 Agent 直接动手」"
    return None


def caller_name(caller):
    kind, _, cid = str(caller).partition(":")
    if kind == "pack":
        return provider_name(cid)
    if kind == "plugin":
        return provider_name(caller)
    return caller


# ---------------------------------------------------------------- 调用
class Ctx(object):
    def __init__(self, caller, cap, conv="", agent="", depth=0, origin_caller=""):
        self.caller = caller
        self.agent = agent
        self.who = agent or caller
        self.origin_caller = origin_caller or caller
        self.conv = conv or ""
        self.depth = depth
        self.capability = cap["name"]
        self.provider = cap["provider"]
        self.journaled = None
        self.confirmed = False   # 2026-12-03：这次是用户确认过的（待确认队列「允许这一次」/ 页面确认）；提供方可据此做第二道检查

    def call(self, name, args=None):
        """以提供方的身份再调别的能力（嵌套层数自动累计并继承最初 caller）。"""
        return call(provider_caller(self.provider), name, args, {"conv": self.conv},
                    _origin_caller=self.origin_caller)

    def journal(self, type, id, name="", summary="", undo=None, snap=None, url="", reason=""):
        """（2026-12-02）write handler 成功后告诉内核这次改了哪个对象、撤销要什么：
        type / id / name = 对象类型、id、显示名（如 "note", "<id>", "周报"）；summary = 一句人话（不写正文）；
        undo = 撤销令牌（对象 id、版本号 / 指纹，≤4KB，不放正文和密钥）；snap = 留底（改之前的字段，单独存、最多 7 天）；
        url = 打开这个对象的同源地址；reason = 不能撤销的原因（给了就标「不能撤销」）。
        只有调用方是 Agent / 联动规则时内核才真正记；其他调用方调它不起作用。多次调用以最后一次为准。"""
        self.journaled = {"ref": {"type": type, "id": id, "name": name, "url": url}, "summary": summary,
                          "undo": undo, "snap": snap, "reason": reason}


def audit(caller, what):
    _util.append_log(state_path("data", "plugin_calls.log"),
                     "%s %s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), caller, str(what)[:600].replace("\n", " ")))


def _audit(caller, what):
    """兼容旧的模块内调用；日志实现统一由 audit() 提供。"""
    return audit(caller, what)


def _err(code, error, msg):
    return code, {"ok": False, "error": error, "msg": msg}


def _normalize(res):
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[0], int):
        code, body = res
    else:
        code, body = 200, res
    if not isinstance(body, dict):
        body = {"ok": 200 <= code < 300, "result": body}
    return code, body


def call(caller, name, args=None, ctx=None, confirmed=False, timeout=None, on_late=None, _origin_caller=None):
    """按能力名调用 -> (状态码, dict)，从不抛异常。caller：agent:<id> / pack:<id> / plugin:<id> / rule:<id> / user / core。
    ctx：{"conv": 会话 id}（要确认时，会话里的后备卡片发到这里）。confirmed=True 只给待确认队列「允许这一次」和用户页面确认用。
    timeout：调用方自己的时限（秒），取它和能力登记的 timeout 里小的那个。"""
    caller = str(caller or "")
    name = str(name or "")
    ctx = ctx if isinstance(ctx, dict) else {}
    t0 = time.monotonic()
    try:
        code, out = _call(caller, name, args, ctx, confirmed, timeout, on_late, _origin_caller)
    except Exception as e:   # 兜底：call 从不抛异常
        print("[capabilities] call %s 出错：%r" % (name[:64], e), flush=True)
        code, out = _err(500, "provider_error", "调用「%s」出错" % name[:64])
    audit(caller or "?", "cap %s -> %s %dms%s" % (name[:64], code, int((time.monotonic() - t0) * 1000),
                                                   (" " + out.get("error")) if isinstance(out, dict) and out.get("error") else ""))
    return code, out


def _call(caller, name, args, ctx, confirmed, timeout=None, on_late=None, _origin_caller=None):
    if not CALLER_RE.fullmatch(caller):
        return _err(400, "bad_caller", "调用方不合法")
    chain = getattr(_tl, "chain", None)
    if caller.startswith("rule:") and not (isinstance(chain, dict) and chain.get("rule") == caller[5:]):
        return _err(403, "forbidden", "rule:<id> 只能由事件总线执行规则动作时使用")
    depth = getattr(_tl, "depth", 0)
    origin_caller = str(_origin_caller or getattr(_tl, "origin_caller", "") or caller)
    origin_kind, _, origin_id = origin_caller.partition(":")
    agent_origin = origin_kind == "agent"
    if depth >= MAX_DEPTH:
        return _err(508, "too_deep", "能力之间嵌套调用超过 %d 层" % MAX_DEPTH)
    cap = get(name)
    if not cap:
        return _err(404, "no_provider", "没有插件提供能力「%s」" % name[:64])
    if not provider_enabled(cap["provider"]):
        return _err(409, "provider_disabled", "提供「%s」的插件「%s」没启用" % (name, provider_name(cap["provider"])))
    try:
        args = validate(cap["schema"], args)
    except ValueError as e:
        return _err(400, "bad_args", str(e)[:300])
    kind, _, cid = caller.partition(":")
    if cap["mode"] == "write" and kind in ("pack", "plugin") and caller != provider_caller(cap["provider"]):
        return _err(403, "cross_write", "插件之间不能直接调会改数据的能力「%s」（调用方 %s）：请改发事件（ctx.emit / WB.emit），"
                                        "交给联动规则或 Agent 去做；读能力不受影响" % (name, caller_name(caller)))
    if agent_origin and cap["mode"] == "write" and not cap["agent"]:
        # agent=False 的 write（notify.push、agent.handoff：只给联动规则当动作）：不给 Agent，也不弹窗问——问了用户允许也执行不了
        return _err(403, "forbidden", "「%s」不给 Agent 调用（只给联动规则当动作）" % name)
    agent = origin_id if agent_origin else ""
    conv = str(ctx.get("conv") or "")
    if not confirmed:
        why = ask_reason(cap, args) if agent_origin else (("high", "") if cap["risk"] == "high" else None)
        if why:
            hook = CONFIRM_HOOK[0]
            if hook and agent_origin:
                return hook(origin_caller, cap, args, {"conv": conv, "agent": agent, "why": why})
            return _err(403, "needs_confirm", "「%s」是高风险能力，每次都要用户确认，只能由 Agent 发起（用户在工作台弹窗里确认）" % name)
    c = Ctx(caller, cap, conv=conv, agent=agent, depth=depth + 1, origin_caller=origin_caller)
    c.confirmed = bool(confirmed)
    box = {}
    call_id = uuid.uuid4().hex
    origin = _changes.current_origin()   # 发起的标签页（handler 线程里记的）；下面 run() 在新线程里，先取出来

    def run():
        _tl.depth = depth + 1
        _tl.chain = chain
        _tl.origin_caller = origin_caller
        journal_id = None
        try:
            res = _normalize(cap["handler"](args, c))
        except ValueError as e:
            res = _err(400, "bad_args", str(e)[:300])
        except PermissionError as e:
            res = _err(403, "forbidden", str(e)[:300])
        except Exception as e:
            print("[capabilities] %s 出错：%r" % (name, e), flush=True)
            res = _err(500, "provider_error", "提供「%s」的插件出错" % name)
        # Agent 操作记录（2026-12-02）：在 handler 线程里记，超时（504）后才写完的也能记上；record 从不抛异常
        record_caller = origin_caller if origin_kind in ("agent", "rule") else caller
        record_kind = record_caller.partition(":")[0]
        if cap["mode"] == "write" and record_kind in ("agent", "rule") and 200 <= res[0] < 300 and res[1].get("ok") is not False:
            journal_id = journal.record(record_caller, cap, c.journaled, has_hook=bool(cap.get("undo")))
        # 数据变更广播（2026-12-02，wbcore/changes.py）：任何调用方的 write 成功后，开着的页面马上跟着变；从不抛异常
        if cap["mode"] == "write" and 200 <= res[0] < 300 and res[1].get("ok") is not False:
            ref = (c.journaled or {}).get("ref") or {}
            _changes.bump_many(change_types(cap, ref.get("type")), ref.get("id") or "", origin,
                               journal.caller_name(record_caller) if record_kind in ("agent", "rule") else "")
        with _pending_calls_lock:
            # 只有记录与广播也结束后才发布结果；_call 的超时检查和此处用同一把锁，
            # 使「正好超时」时要么完整返回，要么登记晚到回调，不会漏通知。
            box["res"] = res
            box["journal_id"] = journal_id
            pending = _pending_calls.pop(call_id, None)
        if pending and pending.get("on_late"):
            try:
                pending["on_late"](res, journal_id)
            except Exception as e:
                print("[capabilities] 晚到结果回调出错：%r" % (e,), flush=True)
    t = threading.Thread(target=run, daemon=True, name="cap-" + name[:40])
    lim = cap["timeout"]
    if timeout is not None:
        try:
            lim = max(0.01, min(lim, float(timeout)))
        except (TypeError, ValueError):
            pass
    t.start()
    t.join(lim)
    with _pending_calls_lock:
        if "res" in box:
            return box["res"]
        # 和 run() 写入 box 使用同一把锁，避免 join 超时与 handler 刚好完成时漏掉晚到回调。
        _pending_calls[call_id] = {"box": box, "on_late": on_late}
    return _err(504, "timeout_pending", "「%s」可能还在执行，请先查结果，不要直接重试" % name)


# 能力名前缀 -> 变更广播的数据域（handler 没调 ctx.journal 说明对象类型时用；用户插件的一律 plugin:<id>）
CHANGE_TYPES = (("todos.", "todo"), ("calendar.", "calendar"), ("notes.", "note"), ("jot.", "note"),
                ("work_records.", "record"), ("files.", "file"), ("clip.", "clip"),
                ("mindmap.", "mindmap"), ("mail.draft", "mail_draft"), ("mail.", "mail"), ("rules.", "rule"),
                ("backup.", "backup"))


def change_types(cap, ref_type=None):
    """一次 write 调用要广播哪些数据域：先看 ctx.journal 给的对象类型，没有就按能力名前缀，再没有按提供方。"""
    prov = str(cap.get("provider") or "")
    if prov.startswith("plugin:"):
        return (prov,)
    if ref_type and isinstance(ref_type, str):
        return _changes.domain_types(ref_type)
    name = str(cap.get("name") or "")
    for p, t in CHANGE_TYPES:
        if name.startswith(p):
            return _changes.domain_types(t)
    return (prov.replace("-", "_") or "other",)


def read_data(caller, name):
    """data.<name> 的数据副本，没有 / 提供方没启用 / 是空的都返回 None（插件 ctx.data 和 /api/agent/data 共用）。"""
    name = str(name or "")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name):
        return None
    code, out = call(caller, "data." + name, {})
    if code != 200:
        return None
    v = out.get("data")
    if not v or (isinstance(v, dict) and not v.get("data") and name != "work_records"):
        return None
    return json.loads(json.dumps(v, ensure_ascii=False, default=str))


def api_list():
    """GET /api/capabilities：能力列表（不含 handler）。2026-12-02 起不再返回授权（「能力与授权」页已去掉）。"""
    return {"ok": True, "capabilities": [public(c) for c in sorted(all_caps(), key=lambda c: c["name"])]}


def api_grant(payload):
    """POST /api/capabilities/grants：已停用（2026-12-02 二期）。旧授权留在 data/cap_grants.json 里，不再读来做判断。"""
    return 410, {"ok": False, "error": "gone",
                 "msg": "「能力与授权」已去掉：能撤销的写 Agent 直接做（系统设置里有总开关），撤销不了的每次弹窗问你；"
                        "插件之间不能直接调会改数据的能力，改发事件交给联动规则或 Agent"}


# ---- 跨模块引用（放文件末尾）----
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.plugins import host  # noqa: E402
from wbcore.config import state_path  # noqa: E402
from wbcore import journal  # noqa: E402
from wbcore import changes as _changes  # noqa: E402
from wbcore import agent_confirm  # noqa: E402
