"""Agent 任务队列、技能包、公网地址、指挥中心状态。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone

from wbcore.chat import (CHAT_DIR, agent_heartbeat, chat_append, chat_load, chat_set_typing_conv,
    group_route_agent, groups_load)
from wbcore.config import BASE, STATE_DIR


# ---- Agent 任务队列（照微信助手的连法：Muse 值班脚本长轮询领任务，见 agentq.py / muse-workbench/）----
import agentq as _agentq
AQ = _agentq.Queue(os.path.join(CHAT_DIR, "agent_tasks.json"), chat_load, chat_append, chat_set_typing_conv,
                   lambda aid, up: chat_set_read(aid, "agent", up), agent_heartbeat,
                   lambda: [a[0] for a in CHAT_AGENTS], NOTIFY_SENDER if "NOTIFY_SENDER" in globals() else "工作台")
AQ.groups = groups_load


def _aq_file_ok(f):
    """交结论时 files 里的每项必须是本工作台 /api/agent/upload 传上来的文件。"""
    url = str((f or {}).get("url") or "")
    m = re.fullmatch(r"/api/chat/file/([0-9a-f]{32}\.[a-z0-9]+)", url)
    if not m or not os.path.isfile(os.path.join(CHAT_UPLOAD_DIR, m.group(1))):
        return None
    ext = m.group(1).rsplit(".", 1)[-1]
    if ext in CHAT_UPLOAD_IMAGE_EXTS:
        return {"image": url}
    return {"file": {"url": url, "name": os.path.basename(str(f.get("name") or m.group(1)))[:80],
                     "size": int(f.get("size") or os.path.getsize(os.path.join(CHAT_UPLOAD_DIR, m.group(1)))),
                     "mime": CHAT_UPLOAD_EXTS.get(ext, "application/octet-stream")}}


AQ.file_ok = _aq_file_ok
AQ.route = group_route_agent
AQ.who = lambda: {a[0]: {"name": a[1], "role": a[4]} for a in CHAT_AGENTS}
SKILL_DIR = os.path.join(BASE, "muse-workbench")
_SKILL_CACHE = {"key": None, "ver": "", "tgz": b""}


def skill_files():
    out = []
    for root, dirs, files in os.walk(SKILL_DIR):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("inbox", "__pycache__")]
        for f in files:
            if f.endswith((".py", ".md")) and not f.startswith("."):
                out.append(os.path.relpath(os.path.join(root, f), SKILL_DIR))
    return sorted(out)


# 正式地址：给 AI 的安装话写它；值班每次领活时拿到它，变了自动改自己的 wb.env（换服务器/域名不用重装）。
# 优先 public_url.txt（接入与调试页可改），其次环境变量 WB_PUBLIC_URL；都没有就用浏览器当前地址。
PUBLIC_URL_FILE = os.path.join(STATE_DIR, "public_url.txt")


def public_url():
    try:
        with open(PUBLIC_URL_FILE, encoding="utf-8") as f:
            v = f.read().strip()
        if v:
            return v.rstrip("/")
    except FileNotFoundError:
        pass
    return (os.environ.get("WB_PUBLIC_URL") or "").strip().rstrip("/")


def set_public_url(v):
    v = (v or "").strip().rstrip("/")
    if v and not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?(/[A-Za-z0-9._~\-/]*)?", v):
        return False
    tmp = PUBLIC_URL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(v + "\n")
    os.replace(tmp, PUBLIC_URL_FILE)
    return True


def agent_overview():
    """指挥中心用：每个 Agent 的连接状态、值班实例、手里的任务、最近动态（只读，不含令牌）。"""
    ver, _ = skill_pack()
    st, online = AQ.status(), AQ.online()
    agents = []
    for x in chat_agent_status():
        aid = x["id"]
        q = dict(st.get(aid) or {})
        t = q.get("task")
        if t:
            msgs = chat_load(aid)
            m = next((m for m in msgs if m.get("id") == t.get("from_id")), None)
            t["text"] = ((m or {}).get("text") or ("[图片]" if (m or {}).get("image") else ""))[:60]
        insts = [dict(o, latest=(not o.get("build") or o.get("build") == ver)) for o in online if o["agent"] == aid]
        agents.append({"id": aid, "name": x.get("name"), "initial": x.get("initial") or "", "role": next((r[4] for r in CHAT_AGENTS if r[0] == aid), ""),
                       "img": x.get("img"), "status": x.get("status"), "status_text": x.get("statusText") or x.get("status_text") or "",
                       "sse": bool(agent_live(aid)), "insts": insts, "queue": q})
    return {"ok": True, "skill": ver, "agents": agents, "events": list(reversed(list(AQ.events)))[:40],
            "rules": {"hb_dead": _agentq.HB_DEAD, "task_max": _agentq.TASK_MAX, "wait_max": _agentq.WAIT_MAX,
                      "max_tries": _agentq.MAX_TRIES, "ctx": _agentq.CTX, "offline_alert": _agentq.OFFLINE_ALERT, "merge": _agentq.MERGE}}


def skill_subs():
    """skill 文档里的占位符：工作台名称、主人说明都来自「系统设置」，不写死在文档里。"""
    o = owner()
    return {"{{WB_TITLE}}": app_title(), "{{WB_OWNER}}": ("（%s）" % o) if o else ""}


def skill_pack():
    """muse-workbench/ 打成 tar.gz；版本号 = 文件内容指纹（改了就变，Muse 端据此自动升级）。"""
    import io, tarfile
    fs = skill_files()
    subs = skill_subs()
    key = (tuple((f, os.path.getmtime(os.path.join(SKILL_DIR, f))) for f in fs), tuple(sorted(subs.items())))
    if key != _SKILL_CACHE["key"]:
        h = hashlib.sha256()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for f in fs:
                data = open(os.path.join(SKILL_DIR, f), "rb").read()
                if f.endswith(".md"):
                    txt = data.decode("utf-8", "replace")
                    for k, v in subs.items():
                        txt = txt.replace(k, v)
                    data = txt.encode("utf-8")
                h.update(f.encode() + b"\0" + data + b"\0")
                ti = tarfile.TarInfo(f)
                ti.size, ti.mtime, ti.mode = len(data), 0, 0o644
                tar.addfile(ti, io.BytesIO(data))
        _SKILL_CACHE.update(key=key, ver=h.hexdigest()[:12], tgz=buf.getvalue())
    return _SKILL_CACHE["ver"], _SKILL_CACHE["tgz"]


def _chat_watch_loop():
    """后台线程：盯 history/typing/read 文件，变了就推 SSE。永不抛错。"""
    last_hist = {}    # agent -> (mtime, size, max_id)
    last_typing = {}  # agent -> (typing, ts)
    last_read = {}    # agent -> (user_up_to, agent_up_to)
    last_stream = {}  # agent -> (stream_id, text)
    while True:
        try:
            for aid in chat_convs():
                try:
                    st = os.stat(chat_history_path(aid))
                    key = (st.st_mtime, st.st_size)
                except Exception:
                    # 文件还没有：记成空基线，第一条消息出现时照样推送
                    last_hist.setdefault(aid, (None, 0))
                    key = None
                prev = last_hist.get(aid)
                if key is None:
                    pass
                elif prev is None:
                    msgs = chat_load(aid)
                    last_hist[aid] = (key, max((m.get("id", 0) for m in msgs), default=0))
                elif key != prev[0]:
                    msgs = chat_load(aid)
                    mx = prev[1]
                    if msgs and max((m.get("id", 0) for m in msgs), default=0) < prev[1]:
                        prev = (prev[0], 0)  # 记录被清空重来
                        mx = 0
                    for m in msgs:
                        mid = m.get("id", 0)
                        if mid > prev[1]:
                            CHAT_HUB.broadcast("message", {"agent": aid, "message": m})
                            if mid > mx:
                                mx = mid
                    last_hist[aid] = (key, mx)
                if aid.startswith("g-"):
                    t = tuple(group_typing_state(aid))
                    if aid not in last_typing:
                        last_typing[aid] = t
                    elif last_typing[aid] != t:
                        last_typing[aid] = t
                        CHAT_HUB.broadcast("typing", {"agent": aid, "typing": bool(t), "who": list(t)})
                    continue
                t = chat_typing_state(aid)
                if aid not in last_typing:
                    last_typing[aid] = t
                elif last_typing[aid] != t:
                    last_typing[aid] = t
                    CHAT_HUB.broadcast("typing", {"agent": aid, "typing": t[0], "ts": t[1]})
                r = chat_read_state(aid)
                if aid not in last_read:
                    last_read[aid] = r
                elif last_read[aid] != r:
                    last_read[aid] = r
                    CHAT_HUB.broadcast("read", {"agent": aid, "user": r[0], "agent_read": r[1]})
                sid, txt, _sts = chat_stream_state(aid)
                cur = (sid, txt)
                prev = last_stream.get(aid)
                if prev is None:
                    last_stream[aid] = cur
                elif cur != prev:
                    last_stream[aid] = cur
                    if sid is None:
                        CHAT_HUB.broadcast("stream", {"agent": aid, "stream_id": prev[0], "text": "", "done": True})
                    else:
                        CHAT_HUB.broadcast("stream", {"agent": aid, "stream_id": sid, "text": txt})
        except Exception:
            pass
        time.sleep(0.5)

def chat_watch_start():
    t = threading.Thread(target=_chat_watch_loop, daemon=True, name="chat-watch")
    t.start()

POLL_OFFLINE_AFTER = 3 * 60   # status.json 心跳（长连每 25 秒、轮询约每分钟）多久没更新算离线；原来 45 分钟


def chat_agent_status():
    out = []
    now = time.time()
    quotas = {}
    try:
        with open(os.path.join(CHAT_DIR, "quota.json"), encoding="utf-8") as f:
            quotas = json.load(f) or {}
    except Exception:
        quotas = {}
    # per-agent quota files: each sub-agent writes its own workspace file
    # /opt/shared/agent-bus/agents/<aid>/quota.json ; present + valid wins
    bus_agents = "/opt/shared/agent-bus/agents"
    for _aid in ("muse", "muse-1", "muse-2", "muse-3", "muse-4"):
        try:
            with open(os.path.join(bus_agents, _aid, "quota.json"), encoding="utf-8") as f:
                _q = json.load(f)
            if isinstance(_q, dict) and isinstance(_q.get("pct"), (int, float)):
                _base = dict(quotas.get(_aid) or {})
                _base.update(_q)
                quotas[_aid] = _base
        except Exception:
            pass
    try:
        aq_st = AQ.status()
        aq_on = {o["agent"] for o in AQ.online()}
    except Exception:
        aq_st, aq_on = {}, set()
    for aid, name, initial, cls, role in CHAT_AGENTS:
        status, status_text = "poll", "轮询模式 · 约 1 分钟取一次"
        json_seen = 0.0
        if aid == "muse":
            status, status_text = "relay", "中继模式 · 约 1 分钟回一次"
        elif aid == "muse-1":
            # muse-1 是平级调度者，不跑轮询心跳；以它是否在收件箱回过消息判断是否已接入
            # （回过 = 已按邀请建了自己的轮询；最近一条用户消息若超过 30 分钟没回，认为可能离线）
            msgs_m1 = chat_load(aid)
            replied = any(m.get("from") == "muse-1" for m in msgs_m1)
            unreplied_old = bool(
                msgs_m1
                and msgs_m1[-1].get("from") == "user"
                and now - msgs_m1[-1].get("ts", 0) > 30 * 60
            )
            if replied and not unreplied_old:
                status, status_text = "poll", "轮询模式 · 约 1 分钟取一次"
            else:
                status, status_text = "offline", "未接入 · 先在它那边说一声"
        else:
            try:
                with open(os.path.join(BUS_DIR, aid, "status.json"), encoding="utf-8") as f:
                    st = json.load(f)
                _ls = st.get("last_seen", "").replace("Z", "+00:00")
                _ls = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", _ls)
                dt = datetime.fromisoformat(_ls)
                json_seen = dt.timestamp()
                if now - json_seen > POLL_OFFLINE_AFTER:
                    status = "offline"
                    status_text = "离线 · 上次在线 " + dt.strftime("%m-%d %H:%M")
            except Exception:
                status = "offline"
                status_text = "离线 · 未见心跳"
        # 用过值班长轮询（agentq 记过 last_seen）的 Agent：不在线就是掉线，ONLINE 秒内变灰，
        # 不再落回「轮询模式」等 status.json 过期（以前要 45 分钟才变灰）。
        aq_last = (aq_st.get(aid) or {}).get("last_seen") or 0
        if aq_last and aid not in aq_on and status != "offline" and not (json_seen and now - json_seen <= POLL_OFFLINE_AFTER):
            status = "offline"
            status_text = "离线 · 上次在线 " + datetime.fromtimestamp(aq_last).strftime("%m-%d %H:%M")
        if agent_live(aid):
            status, status_text = "live", "长连在线 · 消息秒到"
        elif aid in aq_on:
            status, status_text = "live", "值班在线 · 长轮询领任务"
        msgs = chat_load(aid)
        last_time, last_text = "", ""
        if msgs:
            last = msgs[-1]
            last_time = datetime.fromtimestamp(last.get("ts", 0)).strftime("%H:%M")
            last_text = (last.get("text", "") or "")[:40]
            if not last_text and last.get("image"):
                last_text = "[图片]"
        qinfo = quotas.get(aid) or {}
        qp = qinfo.get("pct")
        qa = qinfo.get("as_of", "")
        qr = qinfo.get("reset") or ''
        # 免费额度按周重置：存的重置时间过期后自动顺延 7 天，直到未来
        if qr:
            try:
                _rm = re.match(r"^(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})$", qr.strip())
                if _rm:
                    _mo, _da, _hh, _mi = (int(x) for x in _rm.groups())
                    _now = datetime.now()
                    _rd = datetime(_now.year, _mo, _da, _hh, _mi)
                    while _rd > _now + timedelta(days=7):
                        _rd -= timedelta(days=7)
                    while _rd <= _now:
                        _rd += timedelta(days=7)
                    qr = _rd.strftime("%m-%d %H:%M")
            except Exception:
                pass

        out.append({"id": aid, "name": name, "initial": initial, "cls": cls,
                    "img": "/avatar-" + aid + ".png?v=4",
                    "video": "/avatar-" + aid + ".mp4?v=4" if aid in ("muse", "muse-1", "muse-2", "muse-3", "muse-4") else "",
                    "quota": qp, "quotaAsOf": qa, "quotaReset": qr,
                    "role": role, "status": status, "statusText": status_text,
                    "time": last_time, "lastText": last_text, "watch": _watch_info(aid)})
    return out


def _watch_info(aid):
    try:
        st = AQ.status().get(aid) or {}
        on = [o for o in AQ.online() if o["agent"] == aid]
        return {"online": len(on), "dup": sum(1 for o in on if o.get("dup")), "hosts": [o["host"] for o in on], "build": (on[0]["build"] if on else ""),
                "skill": skill_pack()[0], "pending": st.get("pending", 0), "task": st.get("task")}
    except Exception:
        return {}

def _check_image(data, mime):
    """校验图片格式：png/jpeg/gif/webp 按魔数核对，其余 image/* 信任声明的 mime。"""
    sigs = {
        "image/png": data[:8] == b"\x89PNG\r\n\x1a\n",
        "image/jpeg": data[:3] == b"\xff\xd8\xff",
        "image/gif": data[:6] in (b"GIF87a", b"GIF89a"),
        "image/webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP",
    }
    if mime in sigs:
        return sigs[mime]
    return mime.startswith("image/")


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.chat import (BUS_DIR, CHAT_AGENTS, CHAT_HUB, agent_live, chat_convs, chat_history_path,
    chat_read_state, chat_set_read, chat_stream_state, chat_typing_state, group_typing_state)
from wbcore.config import NOTIFY_SENDER
from wbcore.uploads import CHAT_UPLOAD_DIR, CHAT_UPLOAD_EXTS, CHAT_UPLOAD_IMAGE_EXTS
from wbcore.config import app_title, owner  # noqa: E402
