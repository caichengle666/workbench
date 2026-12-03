"""思维导图 Agent 建议的后台任务登记（离开页面后仍可恢复、取消）。

请求本来就走 Agent 私聊队列，关掉浏览器 Agent 也会继续做；之前缺的是「回来后找得到」：
- 发送成功后登记到 data/mindmap_agent_tasks.json（只存编号、Agent、时间、状态，不存上下文正文）；
- 页面打开时 GET /api/mindmap/agent/tasks 恢复未处理完的任务（7 天内），每个 Agent 的状态现算（pending/ready/stale/invalid）；
- POST /api/mindmap/agent/task {request_id, op: "cancel"|"dismiss"}：取消（之后的回复不再当建议）或从列表移除；
- 后台 tick：某个任务所有 Agent 都有结果时，在提醒会话里说一声（每个任务只说一次）。
- 分叉请求（「让 Agent 分叉」）额外记 kind="fork" 和 focus_text，列表和提醒里显示成「分叉：<节点文字>」；
  旧记录没有这两个字段，按普通建议处理。
- 从文字生成（2026-11-30，gen.py）：记 kind="gen"、gen_title，没有 map_id（还没有导图；map_of 返回 ""，
  不会出现在任何一张导图的任务列表里，删导图也不会取消它）；用户确认创建后每位 Agent 记 created_map；
  list_gen_tasks 单独列出，超过 gen.TIMEOUT_SEC 还没回复算「超时」；tick 在都回来或超时时提醒一次。
- 多张导图（2026-11-30）：每条任务记 map_id（旧记录没有，一律当 main）；列表可按导图过滤；
  导图删除时它的未完成任务一并取消（免得以后同 id 的导图收到不相干的建议）；提醒里非 main 的导图带上导图名。
"""
import json
import os
import re
import threading
import time

from wbcore import mindmap as mindmap_store
from wbcore import util as _util

KEEP_DAYS = 7
MAX_TASKS = 50
_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
_LOCK = threading.Lock()
DONE_STATES = ("ready", "stale", "invalid", "missing")
_LABEL_MAX = 40


def label(task):
    """任务的显示名：分叉显示「分叉：<节点文字>」，普通建议为空串。"""
    if not isinstance(task, dict) or task.get("kind") != "fork":
        return ""
    text = str(task.get("focus_text") or "").strip().replace("\n", " ")
    if len(text) > _LABEL_MAX:
        text = text[:_LABEL_MAX - 1] + "…"
    return "分叉：" + (text or "（节点）")


def map_of(task):
    if isinstance(task, dict) and task.get("kind") == "gen":
        return ""
    mid = task.get("map_id") if isinstance(task, dict) else None
    return mid if isinstance(mid, str) and mid else mindmap_store.MAIN_ID


def _path():
    return os.path.join(mindmap_store.MINDMAP_DIR, "mindmap_agent_tasks.json")


def _load():
    try:
        with open(_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        try:
            os.replace(_path(), _path() + ".bad-%d" % int(time.time()))
        except OSError:
            pass
        return {}


def _save(d):
    cutoff = time.time() - KEEP_DAYS * 86400
    d = {k: v for k, v in d.items() if v.get("created", 0) >= cutoff}
    if len(d) > MAX_TASKS:
        d = dict(sorted(d.items(), key=lambda kv: kv[1].get("created", 0))[-MAX_TASKS:])
    _util.atomic_write_json(_path(), d, makedirs=True)


def record(result):
    """send_requests 成功后调用。result 是它的返回值。"""
    rid = result.get("request_id")
    sent = result.get("sent") or []
    if not sent or not isinstance(rid, str) or not _ID_RE.match(rid):
        return
    with _LOCK:
        d = _load()
        row = {"request_id": rid, "base_revision": result.get("base_revision"), "created": int(time.time()),
               "status": "open", "notified": False,
               "agents": [{"agent": s["agent"], "name": s.get("name") or s["agent"], "applied": 0} for s in sent]}
        mid = result.get("map_id")
        if isinstance(mid, str) and mid and mid != mindmap_store.MAIN_ID:
            row["map_id"] = mindmap_store.valid_map_id(mid)
        focus = result.get("focus")
        if result.get("kind") == "gen":
            row["kind"] = "gen"
            row["gen_title"] = str(result.get("title") or "")[:80]
            row.pop("map_id", None)
        elif result.get("kind") == "fork" and isinstance(focus, dict):
            row["kind"] = "fork"
            row["focus_id"] = str(focus.get("id") or "")[:32]
            row["focus_text"] = str(focus.get("text") or "")[:180]
        d[rid] = row
        _save(d)


def mark_applied(request_id, agent, n):
    with _LOCK:
        d = _load()
        t = d.get(request_id)
        if not t:
            return
        for a in t["agents"]:
            if a["agent"] == agent:
                a["applied"] = int(a.get("applied") or 0) + int(n or 0)
        _save(d)


def _agent_state(agent_mod, aid, rid):
    try:
        r = agent_mod.parse_proposal(aid, rid)
        return r.get("status"), r
    except LookupError:
        return "missing", None
    except Exception as ex:
        return "invalid", {"msg": str(ex)[:200]}


def list_tasks(agent_mod, map_id=None):
    """未关闭的任务（7 天内、最多 20 条）；map_id 给了就只列这张导图的。"""
    with _LOCK:
        d = _load()
    out = []
    for t in sorted(d.values(), key=lambda x: -x.get("created", 0)):
        if t.get("status") in ("cancelled", "dismissed"):
            continue
        if map_id is not None and map_of(t) != map_id:
            continue
        agents = []
        for a in t["agents"]:
            st, _ = _agent_state(agent_mod, a["agent"], t["request_id"])
            agents.append({"agent": a["agent"], "name": a["name"], "status": st, "applied": a.get("applied", 0)})
        row = {"request_id": t["request_id"], "base_revision": t.get("base_revision"), "created": t["created"],
               "agents": agents, "kind": t.get("kind") or "suggest", "label": label(t), "map_id": map_of(t)}
        if t.get("kind") == "fork":
            row["focus_id"] = t.get("focus_id", "")
        out.append(row)
    return out[:20]


def get(request_id):
    """一条任务记录（副本）；没有返回 None。"""
    if not isinstance(request_id, str) or not _ID_RE.match(request_id):
        return None
    with _LOCK:
        t = _load().get(request_id)
    return json.loads(json.dumps(t)) if isinstance(t, dict) else None


def gen_created(request_id, agent):
    t = get(request_id)
    if not t or t.get("kind") != "gen":
        return ""
    for a in t.get("agents") or []:
        if a.get("agent") == agent:
            return str(a.get("created_map") or "")
    return ""


def mark_gen_created(request_id, agent, map_id):
    with _LOCK:
        d = _load()
        t = d.get(request_id)
        if not t:
            return
        for a in t["agents"]:
            if a["agent"] == agent:
                a["created_map"] = map_id
        _save(d)


def _gen_state(agent_mod, t, a, now):
    created = a.get("created_map") or ""
    if created and mindmap_store.mindmap_exists(created):
        return "created"
    st, _ = _agent_state(agent_mod, a["agent"], t["request_id"])
    if st == "pending" and now - t.get("created", 0) > _gen_timeout():
        return "timeout"
    return st


def _gen_timeout():
    from packs.mindmap import gen
    return gen.TIMEOUT_SEC


def list_gen_tasks(agent_mod):
    """「从文字生成」的任务（没关闭的，最多 20 条）。每位 Agent 的状态：pending/ready/invalid/timeout/created/missing。"""
    with _LOCK:
        d = _load()
    now = time.time()
    out = []
    for t in sorted(d.values(), key=lambda x: -x.get("created", 0)):
        if t.get("kind") != "gen" or t.get("status") in ("cancelled", "dismissed"):
            continue
        agents = []
        for a in t["agents"]:
            st = _gen_state(agent_mod, t, a, now)
            row = {"agent": a["agent"], "name": a["name"], "status": st}
            if st == "created":
                row["created_map"] = a["created_map"]
            agents.append(row)
        out.append({"request_id": t["request_id"], "created": t["created"], "title": t.get("gen_title") or "",
                    "agents": agents, "kind": "gen", "label": "从文字生成：" + (t.get("gen_title") or "（未命名）")[:_LABEL_MAX]})
    return out[:20]


def is_cancelled(request_id):
    with _LOCK:
        t = _load().get(request_id)
    return bool(t and t.get("status") == "cancelled")


def cancel_for_map(map_id):
    """导图删除时：把这张导图还没关闭的任务都标成已取消。返回取消了几条。"""
    n = 0
    with _LOCK:
        d = _load()
        for t in d.values():
            if map_of(t) == map_id and t.get("status") == "open":
                t["status"] = "cancelled"
                t["closed_at"] = int(time.time())
                n += 1
        if n:
            _save(d)
    return n


def update(request_id, op, map_id=None):
    if not isinstance(request_id, str) or not _ID_RE.match(request_id) or op not in ("cancel", "dismiss"):
        raise ValueError("任务编号或操作无效")
    with _LOCK:
        d = _load()
        t = d.get(request_id)
        if not t or (map_id is not None and map_of(t) != map_id):
            raise LookupError("没有这个导图任务")
        t["status"] = "cancelled" if op == "cancel" else "dismissed"
        t["closed_at"] = int(time.time())
        _save(d)
    return {"request_id": request_id, "status": t["status"]}


def tick(agent_mod, say):
    """所有 Agent 都有结果的任务，提醒一次。say(text) 由包注册时传入。"""
    with _LOCK:
        d = _load()
    hits = []
    for t in d.values():
        if t.get("status") != "open" or t.get("notified"):
            continue
        if t.get("kind") == "gen":
            now = time.time()
            states = [_gen_state(agent_mod, t, a, now) for a in t["agents"]]
            if all(s in DONE_STATES + ("timeout", "created") for s in states):
                hits.append((t, states))
            continue
        states = [_agent_state(agent_mod, a["agent"], t["request_id"])[0] for a in t["agents"]]
        if all(s in DONE_STATES for s in states):
            hits.append((t, states))
    if not hits:
        return
    with _LOCK:
        d = _load()
        for t, _ in hits:
            if t["request_id"] in d:
                d[t["request_id"]]["notified"] = True
        _save(d)
    for t, states in hits:
        if t.get("kind") == "gen":
            names = "、".join(a["name"] for a in t["agents"])
            name = (t.get("gen_title") or "（未命名）")[:_LABEL_MAX]
            n = sum(1 for s in states if s == "ready")
            if n:
                say("【思维导图 · 从文字生成：%s】%s 的导图草稿回来了（%d 份可预览）。打开「思维导图」→ 顶部提示「预览并创建」，"
                    "确认后才会新建一张导图。" % (name, names, n))
            elif all(s == "timeout" for s in states):
                say("【思维导图 · 从文字生成：%s】%s 超过 %d 分钟没有回复。可以在「思维导图」→ 新建导图 → 从文字生成 里重试，"
                    "或先用「本地初稿」。" % (name, names, _gen_timeout() // 60))
            elif any(s in ("invalid", "missing", "timeout") for s in states):
                say("【思维导图 · 从文字生成：%s】%s 的结果没有通过校验或没有回复，可以在「思维导图」里查看原因并重试。" % (name, names))
            continue
        n = sum(1 for s in states if s == "ready")
        names = "、".join(a["name"] for a in t["agents"])
        tag = label(t)
        mid = map_of(t)
        if mid != mindmap_store.MAIN_ID:
            try:
                title = mindmap_store.mindmap_load(mid)["title"]
            except Exception:
                title = mid
            if len(title) > _LABEL_MAX:
                title = title[:_LABEL_MAX - 1] + "…"
            tag = "「%s」%s" % (title, (" · " + tag) if tag else "")
        what = "分叉建议" if t.get("kind") == "fork" else "建议"
        if tag:
            say("【思维导图 · %s】%s 的%s都回来了（%d 份可审核）。打开「思维导图」→ Agent 建议，逐项勾选后再应用。" % (tag, names, what, n))
        else:
            say("【思维导图】%s 的建议都回来了（%d 份可审核）。打开「思维导图」→ Agent 建议，逐项勾选后再应用。" % (names, n))
