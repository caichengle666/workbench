"""Agent 建待办（2026-11-28）：内核能力 todos.list / todos.create / todos.update（登记在能力注册表 wbcore/plugins/capabilities.py，
Agent 经 POST /api/agent/plugins/call {"capability": "todos.create"}（或 plugin="todos"、action="create"）调用）。

需求：「我是说要让他建待办 功能 打通 不是让他马上给我建一个待办事项」——这里只开能力，Agent 只在用户让它记/提醒时才建。
- Agent 的 write 按统一确认规则处理：可撤销且总开关打开时直接执行，关闭时逐次确认；每个 Agent 每天最多 30 条，建好推手机通知。
- todos.update 只能改 created_by 是自己的待办（用户在界面改过也还算它建的）；不能删。
- 校验、原子写、加锁全走 wbcore/todos.py；提醒沿用待办原有的到点提醒（reminder_at）。
- 包 / 插件不能跨插件直接调用 todos.create / todos.update 等 write 能力（403 cross_write）；需要操作时交给 Agent 或联动规则。
- 联动规则（wbcore/plugins/rules.py）的动作建的待办 created_by="rule:<规则 id>"，首页标「联动建」；规则自己有「发手机通知」动作，这里不再另推。
- Agent / 联动规则每天最多 30 条；todos.update 只能改同一来源建的。
- 黄历（2026-12-04，需求：撞了「忌」就提醒一句、照样建、不拦截）：todos.create 有 due_date、todos.update 改了 due_date 时，
  成功返回多一个 almanac {date, yi, ji}（取法同首页日历）；算不出就不带，不影响建 / 改。撞不撞「忌」完全由 Agent 判断，这里不做关键词表。
"""
import threading
from datetime import date

from wbcore.plugins import capabilities as _caps
from wbcore import todos as _todos
from wbcore import util as _util

_FIELDS = ("id", "title", "due_date", "due_time", "reminder_at", "priority", "done", "created_by")


def _row(r, by):
    out = {k: r.get(k, "") for k in _FIELDS}
    out["created_by"] = r.get("created_by") or "user"
    out["mine"] = bool(by) and r.get("created_by") == by
    return out


def _who_name(by):
    kind, _, cid = by.partition(":")
    if kind == "agent":
        return _chat.agent_name(cid)
    return by


def _push(by, it):
    when = it["due_date"] + ((" " + it["due_time"]) if it["due_time"] else "") if it["due_date"] else "未安排日期"
    body = "%s · %s%s" % (it["title"][:80], when, ("，提醒 " + it["reminder_at"].replace("T", " ")) if it["reminder_at"] else "")
    url = "/"   # 首页日历

    def run():
        try:
            _webpush.send("%s 建了待办" % _who_name(by), body, url, "wb-todo-" + it["id"][:16])
        except Exception as e:
            print("[todos] Agent 建待办通知没发出：%r" % e, flush=True)
    threading.Thread(target=run, daemon=True, name="todo-agent-push").start()


def _creator(ctx):
    """created_by：Agent → agent:<id>；联动规则 → rule:<规则 id>。用户页面不走这里；内核 / 插件调用拒绝。"""
    if ctx.agent:
        return "agent:" + ctx.agent
    kind, _, cid = str(ctx.caller).partition(":")
    if kind == "rule" and cid:
        return "rule:" + cid
    raise PermissionError("待办只能由 Agent 或联动规则调用")


def _by_or_none(ctx):
    try:
        return _creator(ctx)
    except PermissionError:
        return ""


def _journal(ctx, it, summary, undo, snap=None, reason=""):
    """告诉内核这次改了哪条待办（Agent 操作记录，2026-12-02）；只有 Agent / 联动调用时内核才真正记。"""
    ctx.journal("todo", it["id"], name=it["title"], summary=summary, undo=undo, snap=snap,
                url="/?mode=home", reason=reason)


def _almanac(day):
    """待办那天的黄历 {date, yi, ji}；没日期、日期不对、算不出都返回 None（静默跳过，不影响待办本身）。"""
    if not day:
        return None
    try:
        a = _calhub.almanac_brief(date.fromisoformat(day))
        return {"date": a["date"], "yi": a["yi"], "ji": a["ji"]}
    except Exception as e:
        print("[todos] 黄历没取到，跳过：%r" % e, flush=True)
        return None


def _with_almanac(out, day):
    a = _almanac(day)
    if a is not None:
        out["almanac"] = a
    return out


def tool_create(params, ctx):
    by = _creator(ctx)
    try:
        it = _todos.todo_agent_create(by, params)
    except OverflowError as e:
        return 429, {"ok": False, "msg": str(e)}
    _journal(ctx, it, "新建待办「%s」" % it["title"][:40], {"id": it["id"], "fp": _todos.undo_fp(it)})
    if not by.startswith("rule:"):
        _push(by, it)
    label = {"agent": "Agent 建", "rule": "联动建"}[by.split(":", 1)[0]]
    return 200, _with_almanac({"ok": True, "todo": _row(it, by),
                               "msg": "已建待办（标记为%s）%s" % (label, "，用户会收到手机通知" if not by.startswith("rule:") else "")
                               + ("；到点会提醒" if it["reminder_at"] else "")}, it["due_date"])


def tool_update(params, ctx):
    by = _creator(ctx)
    old = {}
    try:
        it = _todos.todo_agent_update(by, params, before=old)
    except PermissionError as e:
        return 403, {"ok": False, "msg": str(e)}
    if it is None:
        return 404, {"ok": False, "msg": "没有这条待办（可能已被用户删掉）"}
    same = _todos.undo_fp(old) == _todos.undo_fp(it)
    what = "勾成完成" if it["done"] and not old.get("done") else "改了"
    _journal(ctx, it, "%s待办「%s」" % (what, it["title"][:40]), None if same else {"id": it["id"], "fp": _todos.undo_fp(it)},
             snap=None if same else {k: old.get(k) for k in _todos.UNDO_FIELDS + ("reminder_sent_at",)},
             reason="这次没有改动任何内容" if same else "")
    moved = it["due_date"] and it["due_date"] != (old.get("due_date") or "")
    return 200, _with_almanac({"ok": True, "todo": _row(it, by), "msg": "已更新"}, it["due_date"] if moved else "")


def tool_list(params, ctx):
    by = _by_or_none(ctx)
    month = params.get("month") or ""
    if not isinstance(month, str):
        raise ValueError("month 要是 YYYY-MM 字符串")
    q = params.get("q") or ""
    if not isinstance(q, str):
        raise ValueError("q 要是字符串")
    r = _todos.todos_query(month)
    rows = r["todos"] + r["unplanned"]
    if not params.get("include_done"):
        rows = [x for x in rows if not x["done"]]
    if q.strip():
        rows = [x for x in rows if q.strip().lower() in x["title"].lower()]
    if params.get("mine"):
        rows = [x for x in rows if by and x.get("created_by") == by]
    total = len(rows)
    return 200, {"ok": True, "month": r["month"], "total": total, "todos": [_row(x, by) for x in rows[:200]],
                 "created_today": _todos.agent_created_today(by) if by else 0, "limit_per_day": _todos.AGENT_CREATE_PER_DAY,
                 "truncated": total > 200, "today": _util.user_today(), "timezone": _util.user_tz_label()}


def undo_create(entry, ctx):
    """撤销 todos.create：还是建的时候的样子就删掉（2026-12-02）。"""
    u = entry["undo"]
    it = _todos.todo_undo_create(u["id"], u["fp"])
    return {"ok": True, "msg": "已删掉待办「%s」" % it["title"][:40]}


def undo_update(entry, ctx):
    """撤销 todos.update：之后没人再改过就恢复成改之前的字段（留底里）。"""
    u = entry["undo"]
    it = _todos.todo_undo_update(u["id"], u["fp"], entry.get("snap"))
    return {"ok": True, "msg": "待办「%s」已恢复成改之前的样子" % it["title"][:40]}


_S = lambda mx, desc: {"type": "string", "max": mx, "desc": desc}   # noqa: E731
_DATE = "YYYY-MM-DD，可省（不填=未安排日期）"
_caps.register("todos.list", tool_list, _caps.CORE, label="日历待办",
               desc="看日历待办（含未安排日期的），带 id 和来源 created_by（user / agent:<id>）、mine=是不是你建的；默认不含已完成",
               schema={"month": _S(7, "YYYY-MM，可省=全部"), "q": _S(300, "标题关键词，可省"),
                       "include_done": {"type": "boolean", "desc": "true 含已完成，可省"},
                       "mine": {"type": "boolean", "desc": "true 只看你建的，可省"}})
_caps.register("todos.create", tool_create, _caps.CORE, mode="write", label="日历待办", meta={"rule_action": True}, undo=undo_create,
               desc="建一条日历待办（只在用户让你记待办/提醒时用，先复述日期时间）；标记为 Agent 建，用户收到手机通知；每个 Agent 每天最多 30 条；成功返回含 almanac {date, yi, ji}（那天的黄历宜 / 忌）：待办事项和「忌」冲突时（如拜访 / 出差撞「出行」、签合同撞「签约」、搬家撞「移徙」）必须在回复里提醒用户一句、问要不要换一天，照样建好不拦截；不冲突不提",
               schema={"title": {"type": "string", "required": True, "max": 300, "desc": "待办内容，必填，≤300 字"},
                       "due_date": _S(10, _DATE), "due_time": _S(5, "HH:MM，可省（要先有 due_date）"),
                       "reminder_at": _S(16, "YYYY-MM-DDTHH:MM 用户设备时区（见 todos.list 的 timezone），可省；到点推送提醒"),
                       "priority": _S(10, "low/normal/high，可省=normal")})
_caps.register("todos.update", tool_update, _caps.CORE, mode="write", label="日历待办", meta={"rule_action": True}, undo=undo_update,
               desc="改你自己用 todos.create 建的待办（别人的/用户的改不了，返回 403）；只改传了的字段；不能删；改了 due_date 时返回含新日期的 almanac {date, yi, ji}，待办事项和「忌」冲突时必须在回复里提醒用户一句、问要不要换一天（不要自己再改日期）",
               schema={"id": {"type": "string", "required": True, "max": 64, "desc": "待办 id，必填"},
                       "title": _S(300, "可省"), "due_date": _S(10, "可省，传空=取消日期"), "due_time": _S(5, "可省"),
                       "reminder_at": _S(16, "可省，改了会重新提醒"), "priority": _S(10, "可省"),
                       "done": {"type": "boolean", "desc": "true/false，可省"}})


# ---- 跨模块引用（放文件末尾）----
from wbcore import chat as _chat  # noqa: E402
from wbcore import webpush as _webpush  # noqa: E402
from wbcore import calhub as _calhub  # noqa: E402
