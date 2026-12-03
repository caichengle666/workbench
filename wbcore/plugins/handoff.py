"""「交给 Agent」：平台通用能力（2026-11-27，需求：大部分插件都要让 Agent 介入）。

任何插件（第一方 packs/ 或用户 plugins/ 的页面插件）都可以把「一句指令 + 若干对象」发到某个 Agent 会话：

  后端：from wbcore.plugins.handoff import handoff
        handoff(plugin_id, conv, text, objects=[{"type", "id", "name", "summary"}], extra="")
  接口：POST /api/handoff {plugin, agent, text, objects}（浏览器：登录 + X-WB: 1）
  前端：static/wb-handoff.js 的 WBHandoff.open({...})；页面插件 SDK 里是 WB.askAgent({...})

- conv 是单聊 Agent 编号或群号（g-…）；群里照「用户发言」的路由规则（@ 谁给谁，没 @ 给管家/全部）。
- 消息以用户身份写进会话（chat_append(conv, "user", …)），所以值班队列照常派单、Agent 会被叫醒。
- 包可以用 r.handoff(fn) 登记对象校验/补充说明：fn(conv, objects) -> {"objects", "extra", "after"}，
  比如文件快传校验文件 id、补上大小/类型和取文件的办法、记下「这个文件交给过谁」。
- 每次交出记一行审计：data/handoff.log（JSON 行，超过 512KB 轮转一份 .1）；不记附加说明里的链接签名。
"""
import json
import os
import re
import threading
import time

MAX_TEXT = 2000
MAX_OBJECTS = 20
MAX_MESSAGE = 16000
TYPE_RE = re.compile(r"[a-z][a-z0-9_-]{0,19}")
OBJ_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_lock = threading.Lock()


def _clean(s, n):
    s = _CTRL_RE.sub(" ", str(s or "")).strip()
    return s[:n]


KERNEL_SOURCES = {"rules": "联动规则"}   # 内核自己交给 Agent 时用的「插件」名（联动规则的 agent.handoff 动作）


def plugin_name(pid):
    """插件的显示名；不认识/没启用返回 None。第一方包看 ext，用户插件看 pluginhost；内核来源看 KERNEL_SOURCES。"""
    if pid in KERNEL_SOURCES:
        return KERNEL_SOURCES[pid]
    try:
        if pid in _ext.PACKS:
            if not _ext.enabled(pid):
                return None
            return str((_ext.PACKS[pid].get("manifest") or {}).get("name") or pid)[:40]
    except Exception:
        return None
    try:
        if _ph.plugin_status(pid) == "on":
            with _ph._lock:
                m = (_ph._REG.get(pid) or {}).get("manifest") or {}
            return str(m.get("name") or pid)[:40]
    except Exception:
        pass
    return None


def norm_objects(objects):
    """校验并清洗附带对象。返回列表；不合格 raise ValueError（人话）。"""
    if objects is None:
        return []
    if not isinstance(objects, list):
        raise ValueError("附带对象要是列表")
    if len(objects) > MAX_OBJECTS:
        raise ValueError("一次最多附带 %d 项" % MAX_OBJECTS)
    out, seen = [], set()
    for o in objects:
        if not isinstance(o, dict):
            raise ValueError("附带对象格式不对")
        typ = str(o.get("type") or "")
        oid = str(o.get("id") or "")
        if not TYPE_RE.fullmatch(typ):
            raise ValueError("附带对象的类型不对")
        if not OBJ_ID_RE.fullmatch(oid):
            raise ValueError("附带对象的 id 不对")
        if (typ, oid) in seen:
            continue
        seen.add((typ, oid))
        out.append({"type": typ, "id": oid, "name": _clean(o.get("name"), 120) or oid,
                    "summary": _clean(o.get("summary"), 500)})
    return out


def build_message(pname, text, objects, extra=""):
    lines = ["【交给 Agent · %s】" % pname, text]
    if objects:
        lines += ["", "附带 %d 项：" % len(objects)]
        for i, o in enumerate(objects, 1):
            row = "%d. [%s] %s（id: %s）" % (i, o["type"], o["name"], o["id"])
            if o.get("summary"):
                row += " — " + o["summary"]
            lines.append(row)
    if extra:
        lines += ["", extra.strip()]
    return "\n".join(lines)


def _audit(row):
    try:
        path = os.path.join(STATE_DIR, "data", "handoff.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with _lock:
            if os.path.exists(path) and os.path.getsize(path) > 512 * 1024:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except Exception as e:
        print("[handoff] 审计日志写不进：%r" % e, flush=True)


def handoff(plugin, conv, text, objects=None, extra="", who="user"):
    """把指令和对象发到 Agent 会话。返回 {"ok", "conv", "msg_id", "objects"}；参数不对 raise ValueError。"""
    plugin = str(plugin or "")
    pname = plugin_name(plugin)
    if not pname:
        raise ValueError("插件不存在或没启用")
    conv = str(conv or "")
    if not chat_conv_ok(conv):
        raise ValueError("没有这个 Agent 或群")
    text = _clean(str(text or "").replace("\r\n", "\n"), MAX_TEXT + 1)
    if not text:
        raise ValueError("请写一句要 Agent 做什么")
    if len(text) > MAX_TEXT:
        raise ValueError("指令太长（最多 %d 字）" % MAX_TEXT)
    objs = norm_objects(objects)
    after = None
    hooks = _ext.items_of("handoff", plugin) if plugin in _ext.PACKS else []
    for h in hooks[:1]:
        res = h["fn"](conv, objs) or {}
        objs = norm_objects(res.get("objects", objs))
        if res.get("extra"):
            extra = (extra + "\n" if extra else "") + str(res["extra"])
        after = res.get("after")
    extra = str(extra or "")[:8000]
    msg = build_message(pname, text, objs, extra)
    if len(msg) > MAX_MESSAGE:
        raise ValueError("内容太长，少选几项再试")
    meta = group_route_user(conv, msg) if conv.startswith("g-") else None
    mid = chat_append(conv, "user", msg, meta=meta)
    if callable(after):
        try:
            after(mid)
        except Exception as e:
            print("[handoff] %s 的 after 出错：%r" % (plugin, e), flush=True)
    _audit({"at": int(time.time()), "who": who, "plugin": plugin, "conv": conv, "msg_id": mid,
            "objects": [[o["type"], o["id"]] for o in objs], "text": text[:200]})
    return {"ok": True, "conv": conv, "msg_id": mid, "objects": len(objs)}


def api_post(payload):
    """POST /api/handoff 的处理：返回 (状态码, dict)。"""
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "格式不对"}
    try:
        out = handoff(payload.get("plugin"), payload.get("agent"), payload.get("text"), payload.get("objects"))
    except ValueError as e:
        return 400, {"ok": False, "msg": str(e)}
    except Exception as e:
        print("[handoff] 出错：%r" % e, flush=True)
        return 500, {"ok": False, "msg": "没发出去，稍后再试"}
    return 200, out


# ---- 跨模块引用（放在文件末尾，避免循环导入）----
from wbcore.config import STATE_DIR  # noqa: E402
from wbcore.chat import chat_append, chat_conv_ok, group_route_user  # noqa: E402
from wbcore.plugins import packs as _ext  # noqa: E402
from wbcore.plugins import host as _ph  # noqa: E402


# ---- 内核能力 agent.handoff（2026-11-28，联动第二期）：联动规则「交给 Agent」 ----
def _cap_handoff(args, ctx):
    if ctx.agent:   # 以用户身份发消息：不给 Agent 用（Agent 之间请在群里 @）
        raise PermissionError("agent.handoff 不给 Agent 直接调用")
    ev = _events.current()
    objs, extra = [], ""
    if ev:
        raw = json.dumps(ev.get("payload") or {}, ensure_ascii=False, default=str)
        objs = [{"type": "event", "id": ev["id"], "name": "%s（联动规则：%s）" % (ev["name"], ev.get("rule_name") or ev.get("rule")),
                 "summary": raw[:480]}]
        extra = "触发事件 %s 的内容（JSON）：\n%s" % (ev["name"], raw if len(raw) <= 3000 else raw[:3000] + "…")
    out = handoff("rules", args["agent"], args["text"], objs, extra=extra, who=str(ctx.caller))
    return {"ok": True, "conv": out["conv"], "msg_id": out["msg_id"]}


from wbcore.plugins import capabilities as _caps  # noqa: E402
from wbcore.plugins import events as _events  # noqa: E402
_caps.register("agent.handoff", _cap_handoff, _caps.CORE, mode="write", label="交给 Agent", timeout=15, agent=False,
               meta={"param_choices": {"agent": "agents"}, "rule_action": True},
               desc="把一句提示（联动规则里还会自动带上触发事件的内容）发给指定的 Agent 或群，以用户身份进会话",
               schema={"agent": {"type": "string", "required": True, "max": 64, "desc": "Agent 编号或群号"},
                       "text": {"type": "string", "required": True, "max": MAX_TEXT, "desc": "要 Agent 做什么，≤2000 字"}})
