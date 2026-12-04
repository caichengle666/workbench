"""Agent 聊天：历史读写、SSE 推送、Agent 令牌与长连、群聊。

从 app.py 拆出的内核模块。
"""
import fcntl
import base64, uuid, queue
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone

from wbcore.config import BASE, STATE_DIR


# ==== Agent 干活（原版保留：聊天中枢 + 指挥中心 + 工单池状态）====
# ---- Agent 聊天中枢 v1 ----
CHAT_DIR = os.environ.get("WB_CHAT_DIR", os.path.join(STATE_DIR, "chat"))  # Agent 聊天历史目录（不存在会自动创建）
CHAT_HISTORY_DIR = os.path.join(CHAT_DIR, "history")
CHAT_LOCK = os.path.join(CHAT_DIR, "history.lock")
# Agent 名单：(id, 显示名, 首字母, 头像 class, 职责说明)
# 按你的实际情况改：主 Agent 一个，子 Agent 若干；子 Agent 每 30 分钟来工单池领一次单
CHAT_AGENTS = [
    ("muse", "muse", "M", "muse", "主 Agent · 拆单、验收、汇报"),
    ("muse-2", "muse-2", "2", "m2", "子 Agent · 领单执行"),
]
# 用户在「接入与调试」页改编号/改名/新增/删除后存 chat/agents.json，覆盖上面的默认名单。
# 编号用于令牌、聊天记录、群成员和任务车道；改号时由管理接口迁移这些引用。
AGENTS_FILE = os.path.join(CHAT_DIR, "agents.json")
AGENT_ID_RE = r"[a-z][a-z0-9-]{0,19}"


def agents_load():
    try:
        with open(AGENTS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        out = []
        for a in d if isinstance(d, list) else []:
            aid = str(a.get("id") or "")
            if re.fullmatch(AGENT_ID_RE, aid) and not aid.startswith("g-") and aid not in [x[0] for x in out]:
                nm = str(a.get("name") or aid)[:20]
                out.append((aid, nm, str(a.get("initial") or nm[:1])[:2], str(a.get("cls") or ""), str(a.get("role") or "")[:40]))
        if out:
            return out
    except Exception:
        pass
    return None


def agents_save(lst):
    os.makedirs(CHAT_DIR, exist_ok=True)
    tmp = AGENTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump([{"id": a[0], "name": a[1], "initial": a[2], "cls": a[3], "role": a[4]} for a in lst], f, ensure_ascii=False, indent=1)
    os.replace(tmp, AGENTS_FILE)
    CHAT_AGENTS[:] = lst


CHAT_AGENTS[:] = agents_load() or CHAT_AGENTS
BUS_DIR = os.environ.get("WB_BUS_DIR", os.path.join(STATE_DIR, "agent-bus"))  # 子 Agent 状态目录（工单池状态文件放这里）


# ---- 聊天历史读写（文件锁，防中枢与 agent 并发写坏）----
def _chat_lock():
    os.makedirs(CHAT_DIR, exist_ok=True)
    os.makedirs(CHAT_HISTORY_DIR, exist_ok=True)
    return open(CHAT_LOCK, "w")

def chat_history_path(agent):
    return os.path.join(CHAT_HISTORY_DIR, agent + ".json")

CHAT_SEQ_DIR = os.path.join(CHAT_DIR, "seq")


def _chat_next_id(conv, msgs):
    """新消息号 = max(现存最大号, 删过的最高号) + 1。删/清空后号也不回退，免得值班队列把新消息当成已处理。"""
    floor = 0
    try:
        with open(os.path.join(CHAT_SEQ_DIR, conv + ".json"), encoding="utf-8") as f:
            floor = int(json.load(f).get("max") or 0)
    except Exception:
        pass
    return max(max((m.get("id", 0) for m in msgs), default=0), floor) + 1


def chat_delete_msgs(conv, ids=None):
    """ids=None 清空整段对话；否则删掉这些号。返回删了几条。附件没被剩下的消息引用就一起删。"""
    lock = _chat_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        msgs = chat_load(conv)
        if not msgs:
            return 0
        want = None if ids is None else {int(i) for i in ids}
        gone = [m for m in msgs if want is None or m.get("id") in want]
        keep = [m for m in msgs if not (want is None or m.get("id") in want)]
        if not gone:
            return 0
        os.makedirs(CHAT_SEQ_DIR, exist_ok=True)
        hi = _chat_next_id(conv, msgs) - 1
        with open(os.path.join(CHAT_SEQ_DIR, conv + ".json"), "w", encoding="utf-8") as f:
            json.dump({"max": hi}, f)
        p = chat_history_path(conv)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(keep, f, ensure_ascii=False)
        os.replace(tmp, p)
    finally:
        lock.close()
    def files_of(m):
        out = []
        for u in (m.get("image"), (m.get("file") or {}).get("url") if isinstance(m.get("file"), dict) else None):
            if isinstance(u, str) and u.startswith("/api/chat/file/"):
                out.append(u[len("/api/chat/file/"):])
        return out
    still = {n for m in keep for n in files_of(m)}
    for m in gone:
        for n in files_of(m):
            if n in still or not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]+", n):
                continue
            try:
                os.remove(os.path.join(CHAT_DIR, "uploads", n))
            except Exception:
                pass
    return len(gone)


def chat_load(agent):
    try:
        with open(chat_history_path(agent), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []

QUOTE_MAX = 120   # 引用回复里存的摘要最多多少字（2026-12-04）


def chat_quote_text(m):
    """被引用消息的一行摘要（≤QUOTE_MAX 字）：卡片用卡片标题；图片「[图片]」、文件「[文件] 文件名」，有随附文字接在后面；
    工作台通知去掉开头的【工作台】。只是纯文本，页面上显示时再转义。"""
    m = m if isinstance(m, dict) else {}
    card = m.get("card") if isinstance(m.get("card"), dict) else None
    text = str(m.get("text") or "")
    if card and str(card.get("title") or "").strip():
        text = str(card.get("title"))
    elif m.get("from") == "工作台":
        text = re.sub(r"^【工作台】", "", text)
    text = " ".join(text.split())
    head = ""
    if m.get("image"):
        head = "[图片]"
    elif isinstance(m.get("file"), dict):
        head = ("[文件] " + " ".join(str(m["file"].get("name") or "").split())).strip()
    out = (head + " " + text).strip() if head else text
    if len(out) > QUOTE_MAX:
        out = out[:QUOTE_MAX - 1] + "…"
    return out


def chat_find(conv, mid):
    """会话 conv 里编号 mid 的消息，没有给 None。"""
    for m in chat_load(conv):
        if m.get("id") == mid:
            return m
    return None


def chat_reply_arg(v):
    """解析请求里的 reply_to：没给 / null / 0 / "" → 0；正整数 → 它；别的（字符串、小数、布尔、负数）→ None（调用方回 400）。"""
    if v is None or v == "" or (v == 0 and not isinstance(v, bool)):
        return 0
    if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 10 ** 12:
        return None
    return v


def chat_append(agent, sender, text, image=None, file=None, meta=None):
    """agent 是对话号：单聊 = Agent id，群聊 = 群 id。meta 给群消息带 to / hop；
    meta["reply_to"]（正整数）= 引用回复：在同一会话里找得到那条就存 reply_to + quote{from, text}，找不到静默不带（2026-12-04）。"""
    lock = _chat_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        msgs = chat_load(agent)
        idempotency_key = str((meta or {}).get("idempotency_key") or "")
        if re.fullmatch(r"[A-Za-z0-9:_-]{1,160}", idempotency_key):
            for old in reversed(msgs):
                if old.get("from") == sender and old.get("idempotency_key") == idempotency_key:
                    return old.get("id")
        nid = _chat_next_id(agent, msgs)
        msg = {"id": nid, "from": sender, "text": text, "ts": int(time.time())}
        if meta:
            msg.update({k: v for k, v in meta.items() if k in ("to", "hop")})
            rt = meta.get("reply_to")
            if isinstance(rt, int) and not isinstance(rt, bool) and rt > 0:
                src = next((x for x in msgs if x.get("id") == rt), None)
                if src is not None:
                    msg["reply_to"] = rt
                    msg["quote"] = {"from": str(src.get("from") or ""), "text": chat_quote_text(src)}
            if isinstance(meta.get("card"), dict):   # 卡片消息（插件草稿「做 / 启用」、高风险操作确认），按钮由 /api/chat/card 处理
                msg["card"] = meta["card"]
            if idempotency_key and re.fullmatch(r"[A-Za-z0-9:_-]{1,160}", idempotency_key):
                msg["idempotency_key"] = idempotency_key
        if image:
            msg["image"] = image
        if file:
            msg["file"] = file
        msgs.append(msg)
        p = chat_history_path(agent)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(msgs, f, ensure_ascii=False)
        os.replace(tmp, p)
        return nid
    finally:
        lock.close()

# ---- Agent 聊天 v2：SSE 实时推送（替代 15 秒轮询）----
# history JSON 仍是唯一事实来源；agent 经 chat-helper.py 写文件，
# 后台线程每 0.5 秒看文件 mtime，变了就把新增消息推给连着的浏览器。
CHAT_TYPING_DIR = os.path.join(CHAT_DIR, "typing")
CHAT_READ_DIR = os.path.join(CHAT_DIR, "read")
CHAT_STREAM_DIR = os.path.join(CHAT_DIR, "stream")

def _chat_marker_path(kind_dir, agent):
    return os.path.join(kind_dir, agent + ".json")

def _chat_read_json_file(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else default
    except Exception:
        return default

def chat_read_state(agent):
    """返回 (user 已读到第几条, agent 已读到第几条)。"""
    d = _chat_read_json_file(_chat_marker_path(CHAT_READ_DIR, agent), {})
    try:
        return int(d.get("user") or 0), int(d.get("agent") or 0)
    except Exception:
        return 0, 0

def chat_set_read(agent, who, up_to):
    """写已读标记（who=user|agent），只进不退；原子替换。"""
    os.makedirs(CHAT_READ_DIR, exist_ok=True)
    lock = _chat_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        d = _chat_read_json_file(_chat_marker_path(CHAT_READ_DIR, agent), {})
        try:
            cur = int(d.get(who) or 0)
        except Exception:
            cur = 0
        if int(up_to) > cur:
            d[who] = int(up_to)
            p = _chat_marker_path(CHAT_READ_DIR, agent)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False)
            os.replace(tmp, p)
    finally:
        lock.close()

def chat_typing_state(agent):
    """返回 (正在输入?, ts)。"""
    d = _chat_read_json_file(_chat_marker_path(CHAT_TYPING_DIR, agent), {})
    return bool(d.get("typing")), int(d.get("ts") or 0)

def _chat_stream_path(agent):
    return os.path.join(CHAT_STREAM_DIR, agent + ".json")

def chat_stream_state(agent):
    """返回进行中流 (stream_id, text, ts)；无流返回 (None, '', 0)。"""
    d = _chat_read_json_file(_chat_stream_path(agent), {})
    try:
        sid = d.get("stream_id") or None
        txt = d.get("text") or ""
        ts = int(d.get("ts") or 0)
    except Exception:
        return None, "", 0
    if not sid or not isinstance(txt, str):
        return None, "", 0
    return sid, txt, ts

class _ChatHub:
    """SSE 订阅中心：每连接一个有界队列；队列满了视为掉线，踢掉。"""
    def __init__(self):
        self._lock = threading.Lock()
        self._clients = set()
    def subscribe(self):
        q = queue.Queue(maxsize=200)
        with self._lock:
            self._clients.add(q)
        return q
    def unsubscribe(self, q):
        with self._lock:
            self._clients.discard(q)
    def broadcast(self, event, data):
        line = "event: %s\ndata: %s\n\n" % (event, json.dumps(data, ensure_ascii=False))
        with self._lock:
            dead = []
            for q in list(self._clients):
                try:
                    q.put_nowait(line)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._clients.discard(q)

CHAT_HUB = _ChatHub()


# ==== Agent 长连接口（muse 主动连进来，消息一到就推，不再 1 分钟轮询）====
# 令牌：agent_tokens.json（0600，{agent: token}），首次启动自动为 CHAT_AGENTS 每个生成一个。
# muse 用 Authorization: Bearer <自己的令牌> 连 /api/agent/stream，只能以自己的身份收发。
AGENT_TOKENS_FILE = os.path.join(STATE_DIR, "agent_tokens.json")
AGENT_TOKENS_LOCK = threading.RLock()   # 令牌文件的读-改-写都在这把锁里（改编号迁移期间也持有它）
_AGENT_LIVE = {}            # agent -> 当前长连数
_AGENT_LIVE_LOCK = threading.Lock()


def agent_tokens():
    with AGENT_TOKENS_LOCK:
        return _agent_tokens_unlocked()


def _agent_tokens_unlocked():
    try:
        with open(AGENT_TOKENS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            d = {}
    except Exception:
        d = {}
    changed = False
    for a in CHAT_AGENTS:
        if not d.get(a[0]):
            d[a[0]] = secrets.token_urlsafe(32)
            changed = True
    if changed:
        _write_private(AGENT_TOKENS_FILE, d)
    return d


def agent_from_token(header):
    if not header.startswith("Bearer "):
        return ""
    tok = header[7:].strip()
    for aid, t in agent_tokens().items():
        if t and hmac.compare_digest(t, tok) and aid in [a[0] for a in CHAT_AGENTS]:
            return aid
    return ""


def agent_live(aid):
    with _AGENT_LIVE_LOCK:
        return _AGENT_LIVE.get(aid, 0) > 0


def _agent_live_add(aid, n):
    with _AGENT_LIVE_LOCK:
        _AGENT_LIVE[aid] = max(0, _AGENT_LIVE.get(aid, 0) + n)
    CHAT_HUB.broadcast("agent_status", {"agent": aid, "live": agent_live(aid)})


def agent_unreplied(aid):
    msgs = chat_load(aid)
    last = max((i for i, m in enumerate(msgs) if m.get("from") == aid), default=-1)
    return [m for m in msgs[last + 1:] if m.get("from") == "user"]


def agent_heartbeat(aid):
    try:
        os.makedirs(os.path.join(BUS_DIR, aid), exist_ok=True)
        p = os.path.join(BUS_DIR, aid, "status.json")
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"last_seen": datetime.now().astimezone().isoformat(timespec="seconds"), "via": "stream"}, f)
        os.replace(tmp, p)
    except Exception:
        pass


def chat_set_typing(aid, on):
    os.makedirs(CHAT_TYPING_DIR, exist_ok=True)
    p = _chat_marker_path(CHAT_TYPING_DIR, aid)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"typing": bool(on), "ts": int(time.time())}, f)
    os.replace(tmp, p)

# ---- 群聊：chat/groups.json [{id, name, members, created}]；对话号就是群 id（g-xxxxxx），历史/已读/输入中照单聊的文件放 ----
GROUPS_FILE = os.path.join(CHAT_DIR, "groups.json")
GROUP_ALL = ("全部", "所有人", "all", "All", "ALL")


def groups_load():
    try:
        with open(GROUPS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return [g for g in d if isinstance(g, dict) and re.fullmatch(r"g-[0-9a-f]{6,12}", str(g.get("id", "")))] if isinstance(d, list) else []
    except Exception:
        return []


def groups_save(gs):
    os.makedirs(CHAT_DIR, exist_ok=True)
    tmp = GROUPS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(gs, f, ensure_ascii=False, indent=1)
    os.replace(tmp, GROUPS_FILE)

def _agent_ref_value(value, old, new):
    """只改结构化记录中的 Agent 身份字段，不碰正文、说明或审计文本。"""
    if isinstance(value, dict):
        for key, item in list(value.items()):
            if key in ("from", "agent", "lead", "notify_agent", "conversation_agent") and item == old:
                value[key] = new
            elif key in ("to", "members") and isinstance(item, list):
                value[key] = [new if x == old else x for x in item]
            elif key == "conv" and item == old:
                value[key] = new
            elif key == "key" and isinstance(item, str) and (item == old or item.startswith(old + "|")):
                value[key] = new + item[len(old):]
            else:
                _agent_ref_value(item, old, new)
    elif isinstance(value, list):
        for item in value:
            _agent_ref_value(item, old, new)
    return value

def _agent_json_read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except Exception as e:
        raise ValueError("Agent 相关数据格式异常，未修改：%s" % os.path.basename(path)) from e

def _agent_json_write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o600
    tmp = path + ".rename.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)

# ---- Agent 改编号：整笔迁移，全部成功或全部撤销 ----
# 同一时间只允许一个改编号；Agent 名单增删改、群保存/删除也走这把锁（handler 里），避免和改编号交错。
# 锁顺序（固定，避免死锁）：AGENT_ADMIN_LOCK → plugindraft._lock → agent_confirm._lock（待确认队列，原 plugintools._lock）→ 导图任务锁
#   → 导图文件锁 → AQ.cv → 聊天 flock（chat_append 用的那把）→ AGENT_TOKENS_LOCK。
# 持有聊天 flock 期间不能再调 chat_append / chat_set_read 等会再拿 flock 的函数（同进程不同 fd 也会互斥）。
AGENT_ADMIN_LOCK = threading.RLock()


class AgentRenameError(RuntimeError):
    """改编号失败且撤销也没完全成功：数据可能处于中间状态，需要人工检查。"""


def _file_snapshot(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
        return True, data, os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        return False, None, None


def _file_restore(path, snap):
    existed, data, mode = snap
    if not existed:
        if os.path.lexists(path):
            os.remove(path)
        return
    tmp = path + ".undo.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode if mode is not None else 0o600)
    os.replace(tmp, path)


class _RenameJournal(object):
    """改编号的撤销日志：每做一步记下怎么撤销，失败时倒序撤销。"""

    def __init__(self):
        self._undo = []

    def add(self, what, fn):
        self._undo.append((what, fn))

    def move(self, src, dst):
        os.replace(src, dst)
        self.add("move %s" % os.path.basename(src), lambda: os.replace(dst, src))

    def copy(self, src, dst):
        tmp = dst + ".rename.tmp"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
        self.add("copy %s" % os.path.basename(dst), lambda: os.remove(dst))

    def protect(self, path):
        """接下来要改写 path：先记下原内容（含「原来没有这个文件」），撤销时原样写回。"""
        snap = _file_snapshot(path)
        self.add("restore %s" % os.path.basename(path), lambda: _file_restore(path, snap))

    def write_json(self, path, data):
        self.protect(path)
        try:
            _agent_json_write(path, data)
        finally:
            try:
                os.remove(path + ".rename.tmp")
            except OSError:
                pass

    def rollback(self):
        errors = []
        while self._undo:
            what, fn = self._undo.pop()
            try:
                fn()
            except Exception as e:
                errors.append("%s: %r" % (what, e))
        return errors


def _json_changed(before, after):
    return json.dumps(before, ensure_ascii=False, sort_keys=True) != json.dumps(after, ensure_ascii=False, sort_keys=True)


def _rename_json_file(j, path, old, new):
    """锁内现读现写：读当前内容 → 改 Agent 身份字段 → 有变化才写（先记撤销）。"""
    data = _agent_json_read(path)
    if data is None:
        return
    updated = _agent_ref_value(json.loads(json.dumps(data)), old, new)
    if _json_changed(data, updated):
        j.write_json(path, updated)


def _avatar_steps(j, old, new):
    """头像跟着改名：读的时候先看状态目录、再看代码目录（handler），所以写只写状态目录。
    状态目录里有旧头像 → 改名；只有代码目录里有（容器里 /app 只读）→ 复制一份到状态目录。新编号已有头像就不动。"""
    for ext in ("png", "mp4"):
        src_state = os.path.join(STATE_DIR, "avatar-%s.%s" % (old, ext))
        dst_state = os.path.join(STATE_DIR, "avatar-%s.%s" % (new, ext))
        src_code = os.path.join(BASE, "avatar-%s.%s" % (old, ext))
        if os.path.lexists(dst_state):
            continue
        if os.path.isfile(src_state):
            j.move(src_state, dst_state)
        elif os.path.abspath(BASE) != os.path.abspath(STATE_DIR) and os.path.isfile(src_code):
            j.copy(src_code, dst_state)


def _rename_steps(j, old, new, extra_paths):
    file_dirs = (CHAT_HISTORY_DIR, CHAT_SEQ_DIR, CHAT_READ_DIR, CHAT_TYPING_DIR, CHAT_STREAM_DIR)
    moves = [(os.path.join(folder, old + ".json"), os.path.join(folder, new + ".json")) for folder in file_dirs]
    bus_old, bus_new = os.path.join(BUS_DIR, old), os.path.join(BUS_DIR, new)
    queue_path = os.path.join(CHAT_DIR, "agent_tasks.json")
    quota_path = os.path.join(CHAT_DIR, "quota.json")

    # 1) 先做全部可验证的校验（都在锁内读当前文件）；不通过就一步都不做。
    for _src, dst in moves:
        if os.path.exists(dst):
            raise ValueError("新编号已有聊天或状态数据，请换一个编号")
    if os.path.exists(bus_new):
        raise ValueError("新编号已有值班状态数据，请换一个编号")
    for key in AQ.st:
        if key == old or key.startswith(old + "|"):
            target_key = new + key[len(old):]
            if target_key in AQ.st and target_key != key:
                raise ValueError("新编号已有排队任务状态，请换一个编号")
    quota = _agent_json_read(quota_path)
    if isinstance(quota, dict) and old in quota and new in quota:
        raise ValueError("新编号已有用量数据，请换一个编号")
    _agent_json_read(GROUPS_FILE)
    if os.path.isdir(CHAT_HISTORY_DIR):
        for name in os.listdir(CHAT_HISTORY_DIR):
            if name.endswith(".json"):
                _agent_json_read(os.path.join(CHAT_HISTORY_DIR, name))
    for path in extra_paths:
        _agent_json_read(path)

    # 2) 迁移；每一步先登记撤销。
    for src, dst in moves:
        if os.path.exists(src):
            j.move(src, dst)
    if os.path.isdir(bus_old):
        j.move(bus_old, bus_new)
    if os.path.isdir(CHAT_HISTORY_DIR):
        for name in sorted(os.listdir(CHAT_HISTORY_DIR)):
            if name.endswith(".json"):
                path = os.path.join(CHAT_HISTORY_DIR, name)
                if isinstance(_agent_json_read(path), list):
                    _rename_json_file(j, path, old, new)
    if isinstance(_agent_json_read(GROUPS_FILE), list):
        _rename_json_file(j, GROUPS_FILE, old, new)
    quota = _agent_json_read(quota_path)
    if isinstance(quota, dict) and old in quota:
        quota[new] = quota.pop(old)
        j.write_json(quota_path, quota)
    for path in extra_paths:
        _rename_json_file(j, path, old, new)
    _avatar_steps(j, old, new)
    # agent_tasks.json 只由 AQ 写：在 AQ 自己的锁里迁移内存里的 st 再保存（调用方已持有 AQ.cv）。
    j.protect(queue_path)
    AQ.rename_agent_locked(old, new, _agent_ref_value, lambda undo: j.add("queue state", undo))


def rename_agent_data(old, new, finalize=None):
    """迁移以 Agent ID 为键/文件名的工作台数据。全部成功或全部撤销。

    finalize(journal) 在同一把锁、同一次迁移里执行（令牌、名单保存），它登记的撤销和数据迁移一起回滚。
    校验不通过抛 ValueError（一步都没做）；中途失败会倒序撤销后再抛原异常；撤销也失败抛 AgentRenameError。
    """
    if old == new:
        return
    from wbcore.plugins import drafts as plugindraft
    from wbcore import agent_confirm as _confirms
    from wbcore import mindmap as mindmap_store
    from packs.mindmap import tasks as mm_tasks, agent as mm_agent
    extra_paths = (plugindraft._tasks_file(), _confirms._file(), mm_tasks._path()) + tuple(mm_agent.undo_paths())   # 每张导图各一份撤销记录
    with AGENT_ADMIN_LOCK, plugindraft._lock, _confirms._lock, mm_tasks._LOCK:
        mm_lock = mindmap_store._lock(exclusive=True)
        try:
            with AQ.cv:
                lock = _chat_lock()
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    with AGENT_TOKENS_LOCK:
                        j = _RenameJournal()
                        try:
                            _rename_steps(j, old, new, extra_paths)
                            if finalize:
                                finalize(j)
                        except BaseException as e:
                            errors = j.rollback()
                            if errors:
                                print("[agent] 改编号 %s→%s 失败，撤销时又出错：%s" % (old, new, "; ".join(errors)[:800]), flush=True)
                                raise AgentRenameError("改编号失败，且有 %d 步没能撤销，请检查数据目录" % len(errors)) from e
                            raise
                    AQ.cv.notify_all()
                finally:
                    lock.close()
        finally:
            mm_lock.close()


def rename_agent(old, new, new_list):
    """整笔改编号：关联数据 + 令牌文件 + Agent 名单，在同一次迁移里，全部成功或全部撤销。"""
    def finalize(j):
        j.protect(AGENT_TOKENS_FILE)
        tokens = _agent_tokens_unlocked()      # 锁内重新读
        if new in tokens:
            raise ValueError("这个编号已有令牌数据，请换一个编号")
        token = tokens.pop(old, None)
        if token:
            tokens[new] = token                # 保留旧令牌，长连值班不用换令牌就能重连
        _write_private(AGENT_TOKENS_FILE, tokens)
        j.protect(AGENTS_FILE)
        before = list(CHAT_AGENTS)

        def restore_list():
            CHAT_AGENTS[:] = before
        j.add("agent list", restore_list)
        agents_save(new_list)
    rename_agent_data(old, new, finalize)


def group_get(gid):
    return next((g for g in groups_load() if g["id"] == gid), None)


def chat_card_get(agent, mid):
    for m in chat_load(agent):
        if m.get("id") == mid and isinstance(m.get("card"), dict):
            return m
    return None


def chat_card_done(agent, mid, done):
    """把卡片标成已处理（按钮消失，显示 done 文字）。返回更新后的消息或 None。"""
    lock = _chat_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        msgs = chat_load(agent)
        hit = None
        for m in msgs:
            if m.get("id") == mid and isinstance(m.get("card"), dict):
                m["card"]["done"] = str(done)[:60]
                hit = m
        if not hit:
            return None
        p = chat_history_path(agent)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(msgs, f, ensure_ascii=False)
        os.replace(tmp, p)
        return hit
    finally:
        lock.close()


def agent_name(aid):
    """Agent 编号 → 显示名；不认识就原样返回编号（文件快传/随手记/待办写回提示共用）。"""
    try:
        for a in CHAT_AGENTS:
            if a[0] == aid:
                return a[1]
    except Exception:
        pass
    return aid


def chat_conv_ok(c):
    return c in [a[0] for a in CHAT_AGENTS] or bool(group_get(c))


def chat_convs():
    return [a[0] for a in CHAT_AGENTS] + [g["id"] for g in groups_load()]


def group_mentions(gid, text, exclude=""):
    """正文里 @ 了哪些成员（按 id 或显示名，长名优先，@全部 = 所有成员）。返回 (成员列表, 是否 @全部)。"""
    g = group_get(gid) or {}
    members = [m for m in (g.get("members") or []) if m != exclude]
    names = {}
    for aid, name, *_r in CHAT_AGENTS:
        if aid in members:
            names[aid] = aid
            names[name] = aid
    hit, every = [], False
    i = text.find("@")
    while i >= 0:
        rest = text[i + 1:]
        for w in GROUP_ALL:
            if rest.startswith(w) and not re.match(r"[A-Za-z0-9_\-]", rest[len(w):len(w) + 1]):
                every = True
        for nm in sorted(names, key=len, reverse=True):
            if rest.startswith(nm) and not re.match(r"[A-Za-z0-9_\-]", rest[len(nm):len(nm) + 1]):
                if names[nm] not in hit:
                    hit.append(names[nm])
                break
        i = text.find("@", i + 1)
    if every:
        return members, True
    return hit, False


def group_hop_max(g):
    try:
        return max(1, min(20, int((g or {}).get("hop_max") or _agentq.HOP_MAX)))
    except Exception:
        return _agentq.HOP_MAX


def group_lead(g):
    g = g or {}
    lead = g.get("lead") or ""
    return lead if lead in (g.get("members") or []) else ""


def group_route_user(gid, text):
    """你在群里发的：@ 了谁就给谁；没 @ 时群里设了管家就只给管家，没设就给全部成员。"""
    g = group_get(gid) or {}
    hit, _every = group_mentions(gid, text)
    if hit:
        return {"to": hit, "hop": 0}
    lead = group_lead(g)
    return {"to": [lead] if lead else list(g.get("members") or []), "hop": 0}


def group_route_agent(gid, sender, text, hop, frm=None):
    """Agent 在群里回的：@ 了别的成员就接力给它；管家派的活，成员回复没 @ 人就默认交回管家；超过本群接力上限不再派。"""
    g = group_get(gid) or {}
    hit, _every = group_mentions(gid, text, exclude=sender)
    if not hit:
        lead = group_lead(g)
        if lead and sender != lead and lead in (frm or ()):
            hit = [lead]
    if not hit:
        return {"to": [], "hop": hop}
    if hop > group_hop_max(g):
        return {"to": [], "hop": hop, "blocked": True}
    return {"to": hit, "hop": hop}


def group_typing_state(gid):
    d = _chat_read_json_file(_chat_marker_path(CHAT_TYPING_DIR, gid), {})
    who = [w for w, ts in (d.get("who") or {}).items() if time.time() - ts < 600]
    return who


def chat_set_typing_conv(conv, agent, on):
    if conv == agent:
        chat_set_typing(agent, on)
        return
    os.makedirs(CHAT_TYPING_DIR, exist_ok=True)
    lock = _chat_lock()
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        p = _chat_marker_path(CHAT_TYPING_DIR, conv)
        d = _chat_read_json_file(p, {})
        who = d.get("who") if isinstance(d.get("who"), dict) else {}
        if on:
            who[agent] = int(time.time())
        else:
            who.pop(agent, None)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"who": who, "ts": int(time.time())}, f)
        os.replace(tmp, p)
    finally:
        lock.close()


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.agent import AQ, _agentq
from wbcore.auth import _write_private
