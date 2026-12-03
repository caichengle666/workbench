"""Agent 调能力（插件工具）：工具清单 = 能力注册表里 agent=True、提供方已启用的能力（内核、第一方包、用户插件都在里面）。

权限（服务端每次调用都查，见 wbcore/plugins/capabilities.py；2026-12-02 二期改写，「能力与授权」已去掉）：
- read：直接调（隐私数据看各包自己的「允许 Agent 读…」开关）。
- write：有撤销钩子、系统设置的总开关「让 Agent 直接动手（能撤销的）」开着 → 直接执行，记进「Agent 最近做了什么」，用户 7 天内能撤销；
         撤销不了的、对外发送 / 删除 / 恢复备份 / 花钱、risk="high"、总开关关着 → 进待确认队列（wbcore/agent_confirm.py）返回 202，
         工作台每个开着的页面弹窗「Agent 想要 X」[拒绝] [允许这一次]，会话里也有一张后备卡片；10 分钟没人处理视为拒绝。
         允许这一次才执行（执行前再查一遍启停、参数），结果以用户消息回到会话。
- 所有调用记在 data/plugin_calls.log。

接口（Authorization: Bearer <Agent 令牌>）：
  GET  /api/agent/plugins/tools               能调的能力清单（capability、params=schema、mode、risk、allowed、needs_confirm、why）
  POST /api/agent/plugins/call                {capability, params, conv?}；也可写 {plugin, action}（= 能力名按第一个点拆开）
  GET  /api/agent/plugins/confirm?id=...      待确认的状态和结果（pending / running / done / failed / denied / expired）
  GET  /api/agent/data?name=notes             只读数据 data.<name>（和插件 ctx.data 一样）
"""
def _audit(aid, what):
    _caps.audit(aid, what)


def tools(aid):
    from wbcore import journal as _journal
    rows = []
    for cap in agent_caps():
        plugin, _, action = cap["name"].partition(".")
        ask = _caps.ask_reason(cap)
        if ask:
            why = "每次都要用户在工作台弹窗里点「允许这一次」（%s），%d 分钟没人处理视为拒绝" % (ask[1], _ac.TTL // 60)
        elif cap["mode"] == "write":
            why = "会改数据：直接执行，用户 %d 天内能在首页「Agent 最近做了什么」撤销" % _journal.KEEP_DAYS
        else:
            why = ""
        if not ask and cap.get("ask_if"):   # 2026-12-03：按参数决定要不要问（如 mail.trash 删 cloud-mail 邮件）
            why += "；有些对象撤销不了，那一次会先问用户（见能力说明）"
        rows.append({"capability": cap["name"], "plugin": plugin, "plugin_name": cap["label"] or _caps.provider_name(cap["provider"]),
                     "provider": cap["provider"], "action": action, "desc": cap["desc"], "params": cap["schema"],
                     "mode": cap["mode"], "write": cap["mode"] == "write", "risk": "high" if cap["risk"] == "high" else "",
                     "allowed": True, "needs_confirm": bool(ask), "ask": ask[0] if ask else "", "why": why,
                     "maybe_confirm": bool(not ask and cap.get("ask_if"))})
    data = [c["name"][len("data."):] for c in _caps.all_caps("data.") if _caps.provider_enabled(c["provider"])]
    return {"ok": True, "tools": rows, "data": data, "direct": _ac.direct_on(),
            "how": "POST /api/agent/plugins/call {capability, params, conv}（或 {plugin, action, …}）；params 按每行的 params（schema：type/required/max）传，"
                   "不认识的参数、缺必填、类型不对返回 400；needs_confirm 的会返回 202 和 confirm_id：用户在工作台弹窗里点「允许这一次」才执行，"
                   "结果会以用户消息回到会话，也可 GET /api/agent/plugins/confirm?id= 查；10 分钟没人处理视为拒绝，不要重复发起"}


def agent_caps():
    """能力注册表里给 Agent 用的（agent=True、提供方已启用），按名字排。"""
    return [c for c in sorted(_caps.all_caps(), key=lambda c: c["name"]) if c["agent"] and _caps.provider_enabled(c["provider"])]


def call(aid, body):
    pid = str(body.get("plugin") or "")
    action = str(body.get("action") or "")
    conv = str(body.get("conv") or aid)
    if not chat_conv_ok(conv):
        conv = aid
    name = str(body.get("capability") or "") or ("%s.%s" % (pid, action) if pid and action else "")
    return _caps.call("agent:" + aid, name, body.get("params"), {"conv": conv})


def confirm_get(aid, cid):
    """GET /api/agent/plugins/confirm?id=：待确认的状态和结果（wbcore/agent_confirm.py）。"""
    return _ac.get(cid)


def user_confirm_code(cid, op):
    """同 user_confirm，多返回 decide 的状态码放最前：(code, ok, msg, done)。
    /api/chat/card 用它：已处理过 / 已超时回 409（和卡片已标 done 时一样），不管后台超时线程和这次点击谁先到。"""
    if op not in ("approve", "deny"):
        return 400, False, "不认识的操作", ""
    code, out = _ac.decide(cid, op, via="chat")
    if code == 404:
        return 404, False, out.get("msg") or "这个确认已经不在了", "已失效"
    if code == 409:
        return 409, False, out.get("msg") or "已经处理过了", _ac.STATUS_TEXT.get(out.get("status"), "已失效")
    if code != 200:
        return code, False, out.get("msg") or "处理失败", ""
    st = out.get("status") or ""
    return 200, bool(out.get("ok")), "" if out.get("ok") else (out.get("msg") or "执行出错"), _ac.STATUS_TEXT.get(st, "已处理")


def data(aid, name):
    """GET /api/agent/data?name=：读能力 data.<name>（和插件 ctx.data 同一份）。"""
    name = str(name or "")
    v = _caps.read_data("agent:" + aid, name)
    if v is None and name == "work_records":
        v = []   # 档案是空的：给空列表，不算「没有」
    _audit(aid, "data %s" % name)
    if v is None:
        return 404, {"ok": False, "msg": "没有这份数据（或对应插件包没启用）"}
    return 200, {"ok": True, "name": name, "data": v}


# ---- 跨模块引用（放在文件末尾，避免循环导入）----
from wbcore.chat import chat_conv_ok  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
from wbcore import agent_confirm as _ac  # noqa: E402
_caps.CONFIRM_HOOK[0] = _ac.create
