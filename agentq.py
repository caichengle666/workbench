#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 任务队列（照 ai-wechat-auto 的 wxtest 任务派发改的，纯标准库）。

聊天页里你发给某个 Agent 的消息 = 它的待办。Agent（Muse 上的 muse-workbench 值班脚本）挂在
GET /api/agent/next?wait=50 上长轮询领任务，想好后 POST /api/agent/task/<id> 交回复。

- 一个 Agent 同一时间只有一条任务在手里（同一个聊天不会两个进程同时回）；连发的消息等最后一条 MERGE 秒没新的再放出，并成一条。
- 租约：任何带令牌的请求都算心跳；HB_DEAD 秒没心跳，它手里的任务收回；单条领走 TASK_MAX 秒没交收回
  （回了「稍等」报了 wait_min 的放宽到最多 WAIT_MAX 秒）。收回后旧结论交上来一律 409 gone，不会回两次。
- redo：Agent 想回复期间你又发了新消息，交上来时回 409 redo + 新消息 + 它刚写的草稿，让它按全部消息重写；每条只拦一次，
  再交要带 seen_upto（证明读过新消息），没带或不够就再回 redo、不发。
- release：处理不了就交还，别的实例马上可领；同一批消息被收回/交还 MAX_TRIES 次就不再派，留一条工作台提示。
- 旧的 SSE /api/agent/stream 和 /api/agent/reply 照旧可用：谁先回都算，回过的消息不会再派。
- 群聊：每个 Agent 在单聊之外，每个它所在的群各有一条「车道」（状态键 agent|群id）。群里消息带 to（该谁处理）和 hop（接力第几棒）；
  to 含自己的才算它的待办。不管几条车道，一个 Agent 同一时间只拿一条任务，先来的先派。群里 Agent 回复里 @ 了别的成员就接力给它，最多 HOP_MAX 棒。
状态存在 chat/agent_tasks.json，重启不丢（重启时在手里的任务视为收回，重新派）。"""
import collections, copy, json, os, re, threading, time, uuid

HB_DEAD = 60          # 多久没心跳算掉线
TASK_MAX = 300        # 单条最长占用
WAIT_MAX = 480        # 回了稍等后最长占用（从领到算）
MERGE, MERGE_CAP = 5, 30
TYPE_HOLD, TYPE_CAP = 6, 90     # 用户还在输入框里打字：再等最多 6 秒一次、整批最多 90 秒
MAX_TRIES = 3
CTX = 30              # 任务带最近多少条聊天当上下文
ONLINE = 180           # 多少秒内来过请求算在线
OFFLINE_ALERT = 3600  # 值班断线多久在聊天里提醒
HOP_MAX = 3           # 群里 Agent 之间 @ 接力默认最多几棒（每个群可在群设置里改 hop_max，1-20）
_MINDMAP_REQUEST_RE = re.compile(r"\[MINDMAP_SUGGESTION:([0-9a-f]{32}):([a-z][a-z0-9-]{0,19}):(\d+)\]")
_MINDMAP_REPLY_ID_RE = re.compile(r"[0-9a-f]{32}")
_MINDMAP_REPLY_FIELDS = {"request_id", "base_revision", "summary", "operations"}
_MINDMAP_REPLY_OP_LIMIT = 150


def _mindmap_request_info(message):
    if not isinstance(message, dict) or message.get("from") != "user":
        return None
    lines = str(message.get("text") or "").splitlines()
    match = _MINDMAP_REQUEST_RE.fullmatch(lines[0]) if lines else None
    if not match:
        return None
    try:
        revision = int(match.group(3))
    except ValueError:
        return None
    return match.group(1), match.group(2), revision


def is_mindmap_request(message):
    return _mindmap_request_info(message) is not None


def _mindmap_reply_payload(message):
    if not isinstance(message, dict) or message.get("from") in (None, "", "user"):
        return None
    text = str(message.get("text") or "").strip()
    if not text or len(text) > 40000:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, count=1, flags=re.I)
        text = re.sub(r"\s*```\s*$", "", text, count=1)
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    if (not isinstance(payload, dict) or set(payload) != _MINDMAP_REPLY_FIELDS
            or not isinstance(payload.get("request_id"), str)
            or not _MINDMAP_REPLY_ID_RE.fullmatch(payload["request_id"])
            or type(payload.get("base_revision")) is not int or payload["base_revision"] < 0
            or not isinstance(payload.get("summary"), str) or len(payload["summary"].strip()) > 1000):
        return None
    operations = payload.get("operations")
    if not isinstance(operations, list) or not 1 <= len(operations) <= _MINDMAP_REPLY_OP_LIMIT:
        return None
    for operation in operations:
        if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
            return None
        kind = operation["op"]
        if kind == "set_title":
            if set(operation) != {"op", "title"} or not isinstance(operation["title"], str):
                return None
        elif kind == "add_node":
            node = operation.get("node")
            if (set(operation) != {"op", "node"} or not isinstance(node, dict)
                    or not {"id", "text"} <= set(node) or not set(node) <= {"id", "text", "x", "y", "color"}
                    or not isinstance(node.get("id"), str) or not _MINDMAP_REPLY_ID_RE.fullmatch(node["id"])
                    or not isinstance(node.get("text"), str)
                    or any(type(node.get(k)) not in (int, float) for k in ("x", "y") if k in node)
                    or ("color" in node and not isinstance(node["color"], str))):
                return None
        elif kind == "update_node":
            changes = operation.get("changes")
            if (set(operation) != {"op", "id", "changes"}
                    or not isinstance(operation.get("id"), str) or not _MINDMAP_REPLY_ID_RE.fullmatch(operation["id"])
                    or not isinstance(changes, dict) or not changes
                    or not set(changes) <= {"text", "x", "y", "color"}
                    or ("text" in changes and not isinstance(changes["text"], str))
                    or any(type(changes.get(k)) not in (int, float) for k in ("x", "y") if k in changes)
                    or ("color" in changes and not isinstance(changes["color"], str))):
                return None
        elif kind == "delete_node":
            if (set(operation) != {"op", "id"} or not isinstance(operation.get("id"), str)
                    or not _MINDMAP_REPLY_ID_RE.fullmatch(operation["id"])):
                return None
        elif kind in ("add_edge", "delete_edge"):
            if (set(operation) != {"op", "from", "to"}
                    or any(not isinstance(operation.get(k), str) or not _MINDMAP_REPLY_ID_RE.fullmatch(operation[k])
                           for k in ("from", "to"))):
                return None
        else:
            return None
    return payload


def _mindmap_gen_payload(message):
    """「从文字生成导图」的回复：JSON 对象里有 request_id + tree（层级树）；字段校验交给 packs/mindmap/gen.py。"""
    if not isinstance(message, dict) or message.get("from") in (None, "", "user"):
        return None
    text = str(message.get("text") or "").strip()
    if not text or len(text) > 40000:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, count=1, flags=re.I)
        text = re.sub(r"\s*```\s*$", "", text, count=1)
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    if (not isinstance(payload, dict) or not isinstance(payload.get("tree"), dict)
            or not isinstance(payload.get("request_id"), str) or not _MINDMAP_REPLY_ID_RE.fullmatch(payload["request_id"])):
        return None
    return payload


def _is_mindmap_gen_reply(message, messages):
    payload = _mindmap_gen_payload(message)
    if payload is None:
        return False
    try:
        reply_message_id = int(message.get("id") or 0)
    except (TypeError, ValueError):
        return False
    sender = message.get("from")
    for request in messages:
        info = _mindmap_request_info(request)
        if not info:
            continue
        lines = str(request.get("text") or "").splitlines()
        try:
            request_message_id = int(request.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if (len(lines) >= 2 and lines[1] == "[MINDMAP_GEN]" and 0 < request_message_id < reply_message_id
                and info[0] == payload["request_id"] and info[1] == sender):
            return True
    return False


def is_mindmap_reply(message, messages=None):
    """Only recognize a complete proposal tied to an earlier request for this Agent."""
    if isinstance(messages, (list, tuple)) and _is_mindmap_gen_reply(message, messages):
        return True
    payload = _mindmap_reply_payload(message)
    if payload is None or not isinstance(messages, (list, tuple)):
        return False
    try:
        reply_message_id = int(message.get("id") or 0)
    except (TypeError, ValueError):
        return False
    if reply_message_id <= 0:
        return False
    sender = message.get("from")
    for request in messages:
        info = _mindmap_request_info(request)
        if not info:
            continue
        try:
            request_message_id = int(request.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if (request_message_id > 0 and request_message_id < reply_message_id
                and info == (payload["request_id"], sender, payload["base_revision"])):
            return True
    return False


def is_mindmap_message(message, messages=None):
    return is_mindmap_request(message) or is_mindmap_reply(message, messages)


def legacy_visible_messages(messages):
    """Hide dedicated map tasks from legacy chat-history consumers without a context-isolation protocol."""
    return [m for m in messages if not is_mindmap_message(m, messages)]


def legacy_context(messages, pending=None):
    """Legacy SSE has no per-task context boundary; return no history beside an outstanding map task."""
    pending = messages if pending is None else pending
    if any(is_mindmap_request(m) for m in pending):
        return []
    return legacy_visible_messages(messages)[-6:]


class Queue:
    def __init__(self, path, load, append, typing, read, beat, agents, notice_sender="工作台"):
        self.path = path
        self.load, self.append, self.typing, self.read, self.beat = load, append, typing, read, beat
        self.agents = agents              # () -> [agent id]
        self.sender = notice_sender
        self.utyping = {}                 # 对话号 -> 用户最近一次在打字的时间
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.st = self._read()
        self.seen = {}                    # agent -> {inst: {...}}  只在内存
        self.extra = None                 # () -> str：派任务时附带的工作台实时数据（各插件包的摘要）
        self.groups = lambda: []          # () -> [{"id","name","members"}]：群聊名单
        self.who = None                   # () -> {agent id: {"name","role"}}：用户在工作台给 Agent 起的名字
        self.route = None                 # (群id, 发言 agent, 正文, hop, 本任务消息的发件人集合) -> {"to": [...], "hop": n}：群里 Agent 回复 @ 了谁
        self.events = collections.deque(maxlen=60)   # 最近动态（领到/交回/收回/停派/重名/掉线/恢复/升级），只在内存，给指挥中心看
        self._dup_logged = set()
        self.recent_done = collections.OrderedDict()   # 任务号 -> (agent, inst, 回复消息号)：交回的回执丢了、对方重交时认得出来
        for a in self.st.values():        # 重启：手里的视为收回
            if a.get("task"):
                a["task"] = None
        self._save()

    def ev(self, agent, kind, text):
        self.events.append({"ts": time.time(), "agent": agent, "kind": kind, "text": text})

    # ---- 存取 ----
    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.st, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _a(self, agent):
        return self.st.setdefault(agent, {"done_upto": 0, "task": None, "tries": {}})

    # ---- 车道：单聊 = agent；群 = agent|群id ----
    @staticmethod
    def _split(key):
        return tuple(key.split("|", 1)) if "|" in key else (key, key)

    def _group(self, gid):
        try:
            return next((g for g in self.groups() if g.get("id") == gid), None)
        except Exception:
            return None

    def _lanes(self, agent):
        out = [agent]
        try:
            out += [agent + "|" + g["id"] for g in self.groups() if agent in (g.get("members") or [])]
        except Exception:
            pass
        return out

    def _held(self, agent, now=None):
        """它手里那条任务 (车道键, 任务)；没有返回 (None, None)。now 给了就先收回超时的。退群/删群的车道也算。"""
        keys = [agent] + [k for k in list(self.st) if k.startswith(agent + "|")]
        for k in keys:
            if now is not None:
                self._reap(k, now)
            t = self.st.get(k, {}).get("task")
            if t:
                return k, t
        return None, None

    def user_typing(self, conv):
        with self.lock:
            self.utyping[conv] = time.time()

    def _post(self, conv, agent, text, meta=None):
        if conv == agent:
            return self.append(conv, agent, text)
        return self.append(conv, agent, text, None, None, meta or {"to": [], "hop": 0})

    def _typing(self, conv, agent, on):
        try:
            self.typing(conv, agent, on)
        except Exception:
            pass

    # ---- 心跳 / 在线 ----
    def touch(self, agent, inst="", build="", host=""):
        now = time.time()
        if not inst:                      # 没带实例号（curl、旧 SSE 客户端）：只记心跳，不算值班在线
            try:
                self.beat(agent)
            except Exception:
                pass
            return
        with self.lock:
            s = self.seen.setdefault(agent, {})
            old = s.get(inst) or {}
            since = old["since"] if old and now - old["t"] <= HB_DEAD else now   # 断过再来算新上岗
            if not old or now - old["t"] > HB_DEAD:
                self.ev(agent, "up", "实例 %s 上岗%s" % (inst[:8], ("（" + host + "）") if host else ""))
            elif build and old.get("build") and build != old.get("build"):
                self.ev(agent, "update", "实例 %s 升级 skill %s → %s" % (inst[:8], old["build"][:8], build[:8]))
            s[inst] = {"t": now, "since": since, "build": build, "host": host}
            a = self._a(agent)
            if now - a.get("last_seen", 0) > 60:
                a["last_seen"] = now
                self._save()
            _k, t = self._held(agent)
            if t and t.get("inst") == (inst or "-"):
                t["hb"] = now
        try:
            self.beat(agent)
        except Exception:
            pass

    def dup(self, agent, inst):
        """同一个 agent 令牌已有另一台在值班（更早上岗、且 HB_DEAD 秒内有心跳）：返回那台的信息，本机不派任务。"""
        now = time.time()
        with self.lock:
            insts = self.seen.get(agent, {})
            me = insts.get(inst)
            if not me:
                return None
            for k, v in insts.items():
                if k != inst and now - v["t"] <= HB_DEAD and v["since"] < me["since"]:
                    if inst not in self._dup_logged:
                        self._dup_logged.add(inst)
                        self.ev(agent, "dup", "实例 %s 同名被拦：%s 已有实例 %s 在值班" % (inst[:8], agent, k[:8]))
                    return {"inst": k[:8], "host": v.get("host", ""), "since": int(now - v["since"])}
        return None

    def offline_check(self, notify):
        """断线超过 OFFLINE_ALERT 提醒一次，恢复时再说一声。notify(agent, text)。由后台线程每分钟调。"""
        now = time.time()
        with self.lock:
            for agent in self.agents():
                a = self._a(agent)
                last = a.get("last_seen")
                if not last:
                    continue                      # 从没用值班连法上岗过，不管
                live = any(now - v["t"] <= ONLINE for v in self.seen.get(agent, {}).values())
                if not live and now - last > OFFLINE_ALERT and not a.get("down_alerted"):
                    a["down_alerted"] = now
                    self._save()
                    self.ev(agent, "down", "值班断线超过 %d 分钟" % ((now - last) // 60))
                    notify(agent, "【工作台】%s 的值班已经 %d 分钟没上线了（最后在线 %s）。Muse 那边可能沙箱重建或进程被清：让它跑 python3 watch.py setup，或在接入与调试页重新复制安装话给它。"
                           % (agent, int((now - last) // 60), time.strftime("%m-%d %H:%M", time.localtime(last))))
                elif live and a.get("down_alerted"):
                    a.pop("down_alerted", None)
                    self._save()
                    self.ev(agent, "back", "值班恢复在线")
                    notify(agent, "【工作台】%s 的值班恢复在线了。" % agent)

    def online(self):
        now = time.time()
        out = []
        with self.lock:
            for agent, insts in self.seen.items():
                for inst, v in insts.items():
                    if now - v["t"] <= ONLINE:
                        _k, t = self._held(agent)
                        d = None
                        for k2, v2 in insts.items():
                            if k2 != inst and now - v2["t"] <= HB_DEAD and v2["since"] < v["since"]:
                                d = k2
                        out.append({"agent": agent, "inst": inst[:8], "host": v.get("host", ""), "build": v.get("build", ""), "dup": bool(d),
                                    "ago": int(now - v["t"]),
                                    "doing": (t or {}).get("id", "")[:8] if t and t.get("inst") == inst else ""})
        return out

    # ---- 待办 ----
    def _pending(self, key, msgs=None):
        """还没回、也没处理过的消息（它最后一条回复之后，且 id > done_upto）。单聊：用户发的；群：to 里有它的。"""
        agent, conv = self._split(key)
        msgs = self.load(conv) if msgs is None else msgs
        a = self._a(key)
        stall = set(a.get("stall", []))
        last = max((i for i, m in enumerate(msgs) if m.get("from") == agent and m.get("id") not in stall
                    and not is_mindmap_reply(m, msgs)), default=-1)
        done = a.get("done_upto", 0)
        if conv == agent:
            return [m for m in msgs[last + 1:] if m.get("from") == "user" and m.get("id", 0) > done]
        # 群里别人 @ 它的消息常在它干活时到：不按「它最后一条回复」截断，只看 done_upto
        return [m for m in msgs if agent in (m.get("to") or []) and m.get("from") != agent and m.get("id", 0) > done]

    def _reap(self, key, now):
        a = self.st.get(key)
        t = a.get("task") if a else None
        if not t:
            return
        limit = t.get("extend") or TASK_MAX
        why = "掉线" if now - t.get("hb", 0) > HB_DEAD else ("超时" if now - t["leased_at"] > limit else "")
        if why:
            self._give_back(key, t, why)

    def _give_back(self, key, t, why):
        agent, conv = self._split(key)
        a = self._a(key)
        a["task"] = None
        self.ev(agent, "back_off", "任务 %s 收回（%s），实例 %s" % (t["id"][:8], why, t["inst"][:8]))
        key = str(t["upto"])
        a.setdefault("tries", {})[key] = a["tries"].get(key, 0) + 1
        if a["tries"][key] >= MAX_TRIES:
            a["done_upto"] = max(a.get("done_upto", 0), t["upto"])
            self.ev(agent, "stop", "同一批消息 %d 次没交回，已停派" % MAX_TRIES)
            try:
                self._post(conv, self.sender, "【工作台】这条消息 %s 处理了 %d 次都没交回（最后一次：%s），已停止派发，需要的话再发一次。" % (agent, MAX_TRIES, why))
            except Exception:
                pass
        self._typing(conv, agent, False)
        self._save()

    def _pick(self, agent, inst, now):
        _k, held = self._held(agent, now)
        if held:
            # 同一台又来领：上次派的回包半路断了（它手里没有，才会再来领），把这条原样重发，不算失败次数
            if inst and held.get("inst") == inst:
                msgs = self.load(held.get("conv") or agent)
                new = [m for m in msgs if held["from_id"] <= m.get("id", 0) <= held["upto"]]
                if new:
                    held["resent"] = held.get("resent", 0) + 1
                    held["hb"] = now
                    held["leased_at"] = now      # 它现在才真拿到，租期从现在算
                    self._save()
                    self.ev(agent, "resend", "任务 %s 回包没送到，重发给实例 %s（第 %d 次）" % (held["id"][:8], inst[:8], held["resent"]))
                    return self._payload(held, msgs, new)
            return None
        best = None
        for key in self._lanes(agent):
            conv = self._split(key)[1]
            msgs = self.load(conv)
            new = self._pending(key, msgs)
            if not new:
                continue
            mindmap_at = next((i for i, message in enumerate(new) if is_mindmap_request(message)), None)
            if mindmap_at is not None:
                # Earlier ordinary chat is processed first; a suggestion request is a single isolated task.
                new = new[:mindmap_at] if mindmap_at else [new[0]]
                if not new:
                    continue
            if now - new[-1].get("ts", now) < MERGE and now - new[0].get("ts", now) < MERGE_CAP:
                continue
            if now - self.utyping.get(conv, 0) < TYPE_HOLD and now - new[0].get("ts", now) < TYPE_CAP:
                continue
            if best is None or new[0].get("ts", 0) < best[2][0].get("ts", 0):     # 几条车道都有活：先来的先派
                best = (key, msgs, new)
        if not best:
            return None
        key, msgs, new = best
        conv = self._split(key)[1]
        t = {"id": uuid.uuid4().hex, "agent": agent, "key": key, "conv": conv, "inst": inst or "-", "from_id": new[0]["id"], "upto": new[-1]["id"],
             "leased_at": now, "hb": now, "redo": 0, "extend": None}
        self._a(key)["task"] = t
        self._save()
        g = self._group(conv) if conv != agent else None
        self.ev(agent, "take", "实例 %s 领到任务 %s（%s%d 条消息）" % ((inst or "-")[:8], t["id"][:8], ("群「%s」" % g.get("name", conv)) if g else "", len(new)))
        self._typing(conv, agent, True)
        if conv == agent:
            try:
                self.read(agent, t["upto"])
            except Exception:
                pass
        return self._payload(t, msgs, new)

    @staticmethod
    def _hop_max(g):
        try:
            return max(1, min(20, int((g or {}).get("hop_max") or HOP_MAX)))
        except Exception:
            return HOP_MAX

    def _quoted(self, ms, names=None):
        """引用回复（2026-12-04）：带 quote 的消息给 Agent 时复制一份，正文前加一行「（回复 #id 发送者：「摘要」）」，
        reply_to / quote 字段原样带着；存储里的原文不动。"""
        if names is None:
            names = {}
            if self.who:
                try:
                    names = self.who() or {}
                except Exception:
                    names = {}
        out = []
        for m in ms:
            q = m.get("quote") if isinstance(m, dict) else None
            if not isinstance(q, dict) or not m.get("reply_to"):
                out.append(m)
                continue
            frm = str(q.get("from") or "")
            who = "用户" if frm == "user" else ((names.get(frm) or {}).get("name") or frm or "?")
            m2 = dict(m)
            line = "（回复 #%s %s：「%s」）" % (m.get("reply_to"), who, q.get("text") or "")
            m2["text"] = line + ("\n" + m["text"] if m.get("text") else "")
            out.append(m2)
        return out

    def _payload(self, t, msgs, new):
        mindmap_task = any(is_mindmap_request(m) for m in new)
        ctx = [] if mindmap_task else [m for m in msgs if m.get("id", 0) < new[0]["id"]
                                       and not is_mindmap_message(m, msgs)][-CTX:]
        conv = t.get("conv") or t["agent"]
        names = {}
        if self.who:
            try:
                names = self.who() or {}
            except Exception:
                names = {}
        out = {"id": t["id"], "kind": "chat", "agent": t["agent"], "chat": conv, "new": self._quoted(new, names),
               "context": self._quoted(ctx, names), "upto": t["upto"], "lease": TASK_MAX}
        me = names.get(t["agent"]) or {}
        out["me"] = {"id": t["agent"], "name": me.get("name") or t["agent"], "role": me.get("role") or ""}
        if conv != t["agent"]:
            g = self._group(conv) or {}
            lead = g.get("lead") if g.get("lead") in g.get("members", []) else ""
            out["me"]["is_lead"] = bool(lead) and lead == t["agent"]
            out["group"] = {"id": conv, "name": g.get("name", conv), "members": g.get("members", []), "hop_max": self._hop_max(g), "lead": lead or "",
                            "hop": max([int(m.get("hop") or 0) for m in new] or [0]),
                            "names": {m: (names.get(m) or {}).get("name") or m for m in g.get("members", [])}}
        if self.extra and not mindmap_task:
            try:
                x = self.extra()
                if x:
                    out["workbench"] = x
            except Exception:
                pass
        return out

    def next(self, agent, inst="", wait=25):
        wait = max(0, min(int(wait or 0), 55))
        end = time.time() + wait
        while True:
            with self.lock:
                p = self._pick(agent, inst, time.time())
            if p or time.time() >= end:
                return p
            time.sleep(1)

    def _mine(self, agent, inst, tid):
        _k, t = self._held(agent)
        return t if t and t["id"] == tid and t.get("inst") == (inst or "-") else None

    def submit(self, agent, inst, tid, body):
        """交结论。body: {reply, quote?, wait_min?, redo_ok?, seen_upto?}。返回 (http 状态, json)。"""
        now = time.time()
        with self.lock:
            self._held(agent, now)
            t = self._mine(agent, inst, tid)
            if not t and tid in self.recent_done and self.recent_done[tid][0] == agent:
                # 已经交过了，只是回执半路丢了、它又交一次
                return 200, {"ok": True, "status": "DONE", "note": "already done", "id": self.recent_done[tid][2]}
            if not t:
                return 409, {"ok": False, "error": "gone", "msg": "这条已不是本机的（超时收回、别的实例接手或已处理）"}
            key, conv = t.get("key") or agent, t.get("conv") or agent
            grp = conv != agent
            t["hb"] = now
            reply = (body.get("reply") or "").strip()
            if len(reply) > 20000:
                return 400, {"ok": False, "error": "too long"}
            # 先回稍等、再去查
            if body.get("wait_min") is not None:
                try:
                    w = float(body.get("wait_min"))
                except Exception:
                    w = 3
                self.ev(agent, "wait", "任务 %s 先回稍等，放宽到 %s 分钟" % (t["id"][:8], body.get("wait_min")))
                t["extend"] = min(WAIT_MAX, max(TASK_MAX, now - t["leased_at"] + w * 60 + 30))
                sid = self._post(conv, agent, reply or "稍等，我查一下再回你。")
                a = self._a(key)
                a["stall"] = (a.get("stall", []) + [sid])[-50:]
                self._typing(conv, agent, True)
                self._save()
                return 200, {"ok": True, "status": "WAIT_AI", "left": int(t["leased_at"] + t["extend"] - now)}
            msgs = self.load(conv)
            stall = set(self._a(key).get("stall", []))
            if not grp and any(m.get("from") == agent and m.get("id", 0) > t["upto"] and m.get("id") not in stall and m.get("ts", 0) >= t["leased_at"] for m in msgs) and not self._pending(key, msgs):
                # 已经从旧接口（SSE/reply）回过了
                self._done(key, t)
                return 200, {"ok": True, "status": "DONE", "note": "already replied"}
            if grp:
                newer = [m for m in msgs if agent in (m.get("to") or []) and m.get("from") != agent and m.get("id", 0) > t["upto"]]
            else:
                newer = [m for m in msgs if m.get("from") == "user" and m.get("id", 0) > t["upto"]]
            mindmap_task = any(is_mindmap_request(m) for m in msgs
                               if t["from_id"] <= m.get("id", 0) <= t["upto"])
            if newer and not mindmap_task:
                seen = int(body.get("seen_upto") or 0)
                if not t["redo"] and body.get("redo_ok"):
                    t["redo"] = 1
                    t["upto"] = newer[-1]["id"]
                    t["leased_at"] = max(t["leased_at"], now - TASK_MAX + 120)   # 给它两分钟重写
                    if not grp:
                        self.read(agent, t["upto"])
                    self._save()
                    self.ev(agent, "redo", "任务 %s 期间来了新消息，退回重写" % t["id"][:8])
                    return 409, {"ok": False, "error": "redo", "new": self._quoted(newer), "draft": reply, "upto": t["upto"]}
                if t["redo"] and seen < t["upto"]:
                    return 409, {"ok": False, "error": "redo", "new": self._quoted([m for m in newer if m["id"] > seen] or newer), "draft": reply, "upto": t["upto"]}
            nid, out = 0, {"ok": True, "status": "DONE"}
            atts = []
            for f in (body.get("files") or [])[:10]:
                a = self.file_ok(f) if getattr(self, "file_ok", None) and isinstance(f, dict) else None
                if a is None:
                    return 400, {"ok": False, "error": "bad file", "msg": "files 里的每项要用 act 自动上传后的结果（本地路径写在 files 里即可）"}
                atts.append(a)
            try:   # 可选 reply_to：Agent 针对某条回复（同会话里没有这条 / 格式不对就当没给，不拦回复）
                rto = int(body.get("reply_to") or 0) if not isinstance(body.get("reply_to"), bool) else 0
            except Exception:
                rto = 0
            if reply:
                if grp:
                    hop = max([int(m.get("hop") or 0) for m in msgs if t["from_id"] <= m.get("id", 0) <= t["upto"]] or [0]) + 1
                    meta = {"to": [], "hop": hop}
                    frm = {m.get("from") for m in msgs if t["from_id"] <= m.get("id", 0) <= t["upto"]}
                    if self.route:
                        try:
                            meta = self.route(conv, agent, reply, hop, frm) or meta
                        except TypeError:
                            meta = self.route(conv, agent, reply, hop) or meta
                        except Exception:
                            pass
                    if rto > 0:
                        meta = dict(meta, reply_to=rto)
                    nid = self._post(conv, agent, reply, meta)
                    if meta.get("to"):
                        out["handed_to"] = meta["to"]
                        self.ev(agent, "relay", "群「%s」里 @ 接力给 %s（第 %d 棒）" % ((self._group(conv) or {}).get("name", conv), "、".join(meta["to"]), hop))
                    elif meta.get("blocked"):
                        out["note"] = "已到接力上限 %d 棒，@ 没有派出去" % self._hop_max(self._group(conv) or {})
                else:
                    nid = self.append(agent, agent, reply, None, None, {"reply_to": rto} if rto > 0 else None)
            for a in atts:
                # 附件单独成条，跟在正文后面；群里附件不再 @ 谁
                if grp:
                    nid = self.append(conv, agent, "", a.get("image"), a.get("file"), {"to": [], "hop": 0})
                else:
                    nid = self.append(conv, agent, "", a.get("image"), a.get("file"))
            if atts:
                out["files"] = len(atts)
            self._done(key, t)
            out["id"] = nid
            self.recent_done[tid] = (agent, inst, nid)
            while len(self.recent_done) > 200:
                self.recent_done.popitem(last=False)
            return 200, out

    def _done(self, key, t):
        agent, conv = self._split(key)
        self.ev(agent, "done", "任务 %s 交回，用时 %d 秒" % (t["id"][:8], time.time() - t["leased_at"]))
        a = self._a(key)
        a["done_upto"] = max(a.get("done_upto", 0), t["upto"])
        a["task"] = None
        a["tries"] = {k: v for k, v in a.get("tries", {}).items() if int(k) > a["done_upto"]}
        self._save()
        self._typing(conv, agent, False)
        if conv == agent:
            try:
                self.read(agent, t["upto"])
            except Exception:
                pass

    def release(self, agent, inst, tid, why=""):
        with self.lock:
            t = self._mine(agent, inst, tid)
            if not t:
                return 409, {"ok": False, "error": "gone"}
            self._give_back(t.get("key") or agent, t, why or "交还")
            return 200, {"ok": True, "status": "RELEASED"}

    def rename_agent_locked(self, old, new, ref, remember):
        """改编号：调用方已持有 self.cv。把内存里的车道状态（键 old / old|群号，及值里的 Agent 身份字段）迁到 new 并保存。
        remember(undo) 在保存前登记撤销函数，迁移失败时由调用方倒序撤销。新编号已有车道状态抛 ValueError（什么都没改）。"""
        updated = {}
        for key, value in self.st.items():
            target = new + key[len(old):] if key == old or key.startswith(old + "|") else key
            if target != key and target in self.st:
                raise ValueError("新编号已有排队任务状态，请换一个编号")
            updated[target] = ref(copy.deepcopy(value), old, new)
        before_st, before_seen = self.st, dict(self.seen)
        before_typing, before_done = dict(self.utyping), collections.OrderedDict(self.recent_done)

        def undo():
            self.st, self.seen = before_st, before_seen
            self.utyping, self.recent_done = before_typing, before_done
            self._save()
        remember(undo)
        self.st = updated
        self.seen = {k: v for k, v in self.seen.items() if k not in (old, new)}   # 实例登记作废，新编号来领任务时重新登记
        if old in self.utyping:
            self.utyping = dict(self.utyping)
            self.utyping[new] = self.utyping.pop(old)
        self.recent_done = collections.OrderedDict(
            (tid, ((new,) + tuple(v[1:])) if isinstance(v, tuple) and v and v[0] == old else v)
            for tid, v in self.recent_done.items())
        self._save()

    def reload_after_agent_rename(self, old, new):
        """读取已迁移的车道数据，让新编号立即接续未完成任务。"""
        with self.cv:
            self.st = self._read()
            self.seen.pop(old, None)
            self.seen.pop(new, None)
            self.cv.notify_all()

    def status(self):
        now = time.time()
        with self.lock:
            out = {}
            for agent in self.agents():
                hk, t = self._held(agent, now)
                up = t["upto"] if t else 0
                lanes = self._lanes(agent)
                pend = sum(len([m for m in self._pending(k) if not (k == hk and m.get("id", 0) <= up)]) for k in lanes)
                out[agent] = {"pending": pend,
                              "task": {"id": t["id"][:8], "inst": t["inst"][:8], "held": int(now - t["leased_at"]), "chat": t.get("conv") or agent,
                                       "left": int(t["leased_at"] + (t.get("extend") or TASK_MAX) - now), "redo": t.get("redo", 0),
                                       "from_id": t.get("from_id"), "upto": t.get("upto")} if t else None,
                              "last_seen": int(self._a(agent).get("last_seen") or 0),
                              "stopped": sum(1 for k in lanes for v in self._a(k).get("tries", {}).values() if v >= MAX_TRIES)}
            return out
