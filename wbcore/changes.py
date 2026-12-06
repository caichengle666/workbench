"""数据变更广播（2026-12-02）：不管数据是谁改的，所有开着的页面马上跟着变。

用户原话：「不只是待办，其他的联动也要这样」。改数据的可能是 Agent、联动规则、用户撤销、用户在另一台设备 / 另一个标签页、
包的后台任务（新邮件到达、插件定时任务）。这里只广播「哪个数据域的哪个对象变了」，不带内容；页面收到后自己重读。

- 内存里一个单调递增的 seq + 最近 BUFFER_MAX 条的环形缓冲，每条 {seq, type, id, at, origin, by}。
  type 是粗粒度的数据域（todo、calendar、note、file、clip、mindmap、mail、mail_draft、rule、agent_action、home_layout…，
  用户插件 plugin:<id>）；origin 是发起请求的标签页 id（请求头 X-WB-Client，页面用来跳过自己刚改的）；
  by 是谁改的显示名（Agent 名 / 联动「规则名」，用户自己改的为空）。
- 进程重启 seq 从 0 重来，所以带一个启动 EPOCH：页面带着旧 epoch 来补发，或 since 已经掉出缓冲区，就回一条 {reset: true}，
  页面全量重读。
- bump() 线程安全、从不抛异常；在哪里调见 docs/PLUGIN_DEV.md §20。浏览器的 POST 写接口由 handler 按路径前缀统一 bump
  （post_types），能力注册表的 write 调用、操作记录 / 撤销、包的后台写入各自 bump。
- 推送：GET /api/changes/stream（SSE），兜底 GET /api/changes?since=&wait=25（长轮询）。只给浏览器会话，Agent 令牌 401。
  ThreadingHTTPServer 每个连接占一个线程，所以 SSE 连接数有上限（STREAM_MAX，同一会话 STREAM_PER_SESSION，
  超了先挤掉这个会话最早的那条），每条最长 STREAM_MAX_AGE 秒后由服务器关掉、页面带 since 重连；长轮询同时最多 POLL_MAX 个在等，
  多了立即返回不等。
"""
import collections
import hashlib
import json
import re
import secrets
import threading
import time

BUFFER_MAX = 500            # 环形缓冲：最近这么多条可以补发
EPOCH = "%x%s" % (int(time.time()), secrets.token_hex(3))   # 进程启动标识，seq 回退（重启）时页面据此全量重读
STREAM_MAX = 32             # SSE 同时连接上限（每条占一个线程）
STREAM_PER_SESSION = 4      # 同一登录会话最多几条（一个标签页只开一条；多了多半是断网留下的僵尸，挤掉最早的）
STREAM_MAX_AGE = 15 * 60    # 一条 SSE 最长活多久（秒），到点服务器主动关，页面带 since 重连，防止半开连接一直占线程
POLL_MAX = 16               # 长轮询同时在等的上限，超了立即返回（不等）
POLL_WAIT_MAX = 25          # 长轮询最长等多久（秒）
PING = 25                   # 心跳间隔（秒），和聊天 SSE 一样
TICK = 5                    # 等待粒度（秒）：到点检查会话、被挤掉、最长时长
SESSION_RECHECK = 60        # 每隔多久重查一次登录会话（退出登录后连接最多再活这么久）
LEGACY_STREAM_MAX = 32      # 聊天 + Agent SSE 共用的连接池（不含 /api/changes/stream）
LEGACY_STREAM_PER_SESSION = 4
LEGACY_STREAM_PER_AGENT = 4
LEGACY_STREAM_MAX_AGE = 15 * 60
LEGACY_SESSION_RECHECK = 60
LEGACY_TICK = 5

TYPE_RE = re.compile(r"[a-z][a-z0-9_]{0,23}(?::[a-z0-9][a-z0-9_.-]{0,39})?\Z")
ORIGIN_RE = re.compile(r"[A-Za-z0-9_-]{6,40}\Z")
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")

_cond = threading.Condition()
_buf = collections.deque(maxlen=BUFFER_MAX)
_seq = [0]
_tl = threading.local()
_warned = [0]


# ---------------------------------------------------------------- 记一条
def clean_origin(v):
    """请求头 X-WB-Client 的值：只认 6–40 位字母数字 _-，别的当没有。"""
    v = str(v or "").strip()
    return v if ORIGIN_RE.fullmatch(v) else ""


def set_origin(v):
    """handler 每个请求开头调：记下这个线程正在处理的请求来自哪个标签页（keep-alive 下一个线程会处理多个请求，所以每次都设）。"""
    _tl.origin = clean_origin(v)


def current_origin():
    return getattr(_tl, "origin", "") or ""


def _clean_type(t):
    t = str(t or "").strip().lower()
    return t if TYPE_RE.fullmatch(t) else "other"


def bump(type, id="", origin=None, by=""):
    """广播一条变更 -> 新的 seq（出错返回 0）。线程安全，从不抛异常。
    type：数据域；id：对象 id（可空，空 = 这个域整体变了）；origin：发起的标签页 id，省略 = 当前请求线程的；
    by：谁改的显示名（Agent / 联动规则，用户自己改的留空）。"""
    try:
        rec = {"type": _clean_type(type), "id": _CTRL.sub(" ", str(id if id is not None else ""))[:80],
               "at": int(time.time()), "origin": clean_origin(current_origin() if origin is None else origin),
               "by": _CTRL.sub(" ", str(by or ""))[:40]}
        with _cond:
            _seq[0] += 1
            rec["seq"] = _seq[0]
            _buf.append(rec)
            _cond.notify_all()
        return rec["seq"]
    except Exception as e:   # 广播失败绝不影响写操作本身
        if time.time() - _warned[0] > 60:
            _warned[0] = time.time()
            print("[changes] 广播失败（写操作不受影响）：%r" % (e,), flush=True)
        return 0


def bump_many(types, id="", origin=None, by=""):
    """同一个对象涉及几个数据域时（比如待办也是日历上的一项）。"""
    last = 0
    for t in types or ():
        last = bump(t, id, origin, by) or last
    return last


def current():
    """-> (epoch, 当前 seq)。页面出页时带上，打开连接时从这里补发，出页到连上之间的变更不会漏。"""
    with _cond:
        return EPOCH, _seq[0]


def since(seq, epoch=""):
    """-> (reset, items, 当前 seq)。reset=True：epoch 对不上（重启过）/ seq 比现在还大 / 已经掉出缓冲区，页面要全量重读。"""
    with _cond:
        cur = _seq[0]
        if seq is None:
            return False, [], cur
        if (epoch and epoch != EPOCH) or seq > cur or seq < 0:
            return True, [], cur
        if seq == cur:
            return False, [], cur
        oldest = _buf[0]["seq"] if _buf else cur + 1
        if seq < oldest - 1:
            return True, [], cur
        return False, [dict(r) for r in _buf if r["seq"] > seq], cur


def wait(seq, timeout, stop=None):
    """等到 seq 之后有新变更、stop 被置位或超时 -> 有没有新的。"""
    end = time.time() + max(0.0, float(timeout))
    with _cond:
        while _seq[0] <= seq and not (stop is not None and stop.is_set()):
            left = end - time.time()
            if left <= 0:
                break
            _cond.wait(left)
        return _seq[0] > seq


def parse_since(q, headers=None):
    """?since=<seq>&epoch=<epoch> 或 Last-Event-ID: <epoch>.<seq>（EventSource 自己重连时带）-> (seq 或 None, epoch)。
    格式不对当没给（从现在开始推，不补发）。"""
    raw = ((q.get("since") or [""])[0] if q else "") or ""
    epoch = ((q.get("epoch") or [""])[0] if q else "") or ""
    if not raw and headers is not None:
        lei = str(headers.get("Last-Event-ID", "") or "").strip()
        if lei:
            epoch, _, raw = lei.rpartition(".")
    raw, epoch = str(raw).strip(), str(epoch).strip()
    if not re.fullmatch(r"[0-9a-z]{1,40}", epoch or "x"):
        epoch = ""
    if not re.fullmatch(r"[0-9]{1,15}", raw):
        return None, epoch
    return int(raw), epoch


# ---------------------------------------------------------------- 浏览器 POST 写接口按路径映射
# (前缀, 类型或类型元组)。以 / 结尾 = 这一组；以 $ 结尾 = 只认这一个地址；别的 = 这个地址和它下面的（/api/rules、/api/rules/…）。
# 从上往下第一个对上的算。
# 只放「会改数据」的接口：预览 / 试运行 / 测试连接这类读的放 SKIP，避免两个页面互相触发重读。
DOMAIN_ALSO = {"todo": ("calendar",), "record": ("calendar",)}   # 待办、工作记录提醒也在日历上


def domain_types(types):
    """把一个或多个主数据域展开成要广播的完整、有序且去重的数据域元组。"""
    if isinstance(types, str):
        types = (types,)
    out = []
    for domain in types or ():
        if not isinstance(domain, str) or not domain:
            continue
        if domain not in out:
            out.append(domain)
        for extra in DOMAIN_ALSO.get(domain, ()):
            if extra not in out:
                out.append(extra)
    return tuple(out)


POST_SKIP = (
    "/api/chat/", "/api/agent/heartbeat", "/api/agent/typing", "/api/agent/read", "/api/agent/reply", "/api/agent/messages",
    "/api/agent/task/", "/api/agent/release/", "/api/agent/upload", "/api/agent/next", "/api/agent/plugins/",
    "/api/agent/plugin/", "/api/agent/fs/", "/api/agent/exec",
    "/api/player/", "/api/push/", "/api/handoff", "/api/brief/", "/api/backup/",
    "/api/plugins/", "/api/plugin-page/",     # 走能力注册表，write 能力在 capabilities.call 里 bump；首页插件卡片用它读数据，不能在这里 bump
    "/api/settings/test", "/api/settings/qweather/test", "/api/settings/navidrome/test", "/api/settings/music/test",
    "/api/todos/analyze", "/api/jot/render", "/api/jot/embed", "/api/jot/img/upload", "/api/jot/media/",
    "/api/files/upload/init", "/api/files/upload/chunk", "/api/files/upload/cancel",   # 收完最后一块由 packs/files 自己 bump
    "/api/mindmap/agent/preview", "/api/mindmap/agent/send", "/api/mindmap/agent/task",
    "/api/mindmap/gen/preview", "/api/mindmap/gen/send", "/api/mindmap/gen/local$", "/api/mindmap/gen/task",
    "/api/mail/draft/prepare", "/api/mail/oauth/", "/api/mail/account/test", "/api/mail/sync",
    "/api/rules/test", "/api/plugin-admin/draft-exec",
    "/api/agent-admin/rotate", "/api/agent-admin/public-url",
    "/api/device-tz",   # 设备时区上报（2026-12-06）：每台设备打开页面都可能报，不广播
)
POST_TYPES = (
    ("/api/todos/", "todo"),
    ("/api/work-records/", "record"),
    ("/api/notes/", "memo"),                       # 首页便签
    ("/api/jot/", "note"),                         # 随手记（含工作记录分类）
    ("/api/agent/jot/", "note"),                   # Agent 直通路由（不经能力注册表）
    ("/api/agent/files/", "file"),
    ("/api/mindmap/", "mindmap"),
    ("/api/files/clip", "clip"),
    ("/api/files/", "file"),
    ("/api/mail/draft/", "mail_draft"),
    ("/api/mail/att/", "mail_draft"),
    ("/api/mail/", "mail"),
    ("/api/rules", "rule"),
    ("/api/agent-actions/", "agent_action"),
    ("/api/home/layout", "home_layout"),
    ("/api/calendar/", "calendar"),
    ("/api/countdowns/", "countdown"),
    ("/api/nav/pins", "nav"),
    ("/api/plugin-admin/", "plugin"),
    ("/api/agent-admin/", "agent"),
    ("/api/settings/", "settings"),
    ("/api/watch", "watch"),
)


def _hit(path, prefix):
    if prefix.endswith("$"):
        return path == prefix[:-1]
    return path.startswith(prefix) if prefix.endswith("/") else (path == prefix or path.startswith(prefix + "/"))


def post_types(path):
    """浏览器 POST 成功（2xx）后要广播哪些数据域 -> 元组（空 = 不广播）。没登记的 /api/<段>/… 也广播「<段>」，宁可多发不漏。"""
    path = str(path or "")
    if not path.startswith("/api/"):
        return ()
    for p in POST_SKIP:
        if _hit(path, p):
            return ()
    for p, t in POST_TYPES:
        if _hit(path, p):
            return domain_types(t)
    seg = path[5:].split("/", 1)[0].replace("-", "_")
    return (seg,) if TYPE_RE.fullmatch(seg) else ()


def bump_post(path):
    """handler：一次浏览器 / Agent POST 成功后调。"""
    try:
        for t in post_types(path):
            bump(t)
    except Exception:
        pass


# ---------------------------------------------------------------- 连接名额
_slock = threading.Lock()
_streams = {}   # 令牌 -> {"sess", "at", "kick": Event}
_polls = [0]
_legacy_slock = threading.Lock()
_legacy_streams = {}   # 令牌 -> {"identity", "at", "kick": Event}；identity 只存摘要


def _sess_key(tok):
    return hashlib.sha256(("wb-changes:" + str(tok or "")).encode("utf-8")).hexdigest()[:16]


def _acquire_stream(sess):
    """-> (令牌, kick Event) 或 None（满了）。同一会话超过上限先挤掉最早的。"""
    with _slock:
        live = [(k, v) for k, v in _streams.items() if not v["kick"].is_set()]
        mine = sorted([kv for kv in live if kv[1]["sess"] == sess], key=lambda kv: kv[1]["at"])
        while len(mine) >= STREAM_PER_SESSION:
            mine.pop(0)[1]["kick"].set()
        live = [(k, v) for k, v in _streams.items() if not v["kick"].is_set()]
        if len(live) >= STREAM_MAX:
            return None
        tok, ev = secrets.token_hex(8), threading.Event()
        _streams[tok] = {"sess": sess, "at": time.time(), "kick": ev}
    with _cond:
        _cond.notify_all()   # 被挤掉的连接马上醒来退出
    return tok, ev


def _release_stream(tok):
    with _slock:
        _streams.pop(tok, None)


def acquire_legacy_stream(kind, identity):
    """聊天 / Agent SSE 共用连接池。-> (令牌, kick Event) 或 None（全站满）。"""
    if kind not in ("chat", "agent"):
        return None
    per_limit = LEGACY_STREAM_PER_SESSION if kind == "chat" else LEGACY_STREAM_PER_AGENT
    per_limit = max(1, int(per_limit))
    key = "%s:%s" % (kind, hashlib.sha256(("wb-legacy:" + kind + ":" + str(identity or "")).encode("utf-8")).hexdigest()[:16])
    with _legacy_slock:
        live = [(k, v) for k, v in _legacy_streams.items() if not v["kick"].is_set()]
        mine = sorted([kv for kv in live if kv[1]["identity"] == key], key=lambda kv: kv[1]["at"])
        while len(mine) >= per_limit:
            mine.pop(0)[1]["kick"].set()
        live = [(k, v) for k, v in _legacy_streams.items() if not v["kick"].is_set()]
        if len(live) >= LEGACY_STREAM_MAX:
            return None
        tok, ev = secrets.token_hex(8), threading.Event()
        _legacy_streams[tok] = {"identity": key, "at": time.time(), "kick": ev}
    return tok, ev


def release_legacy_stream(tok):
    with _legacy_slock:
        _legacy_streams.pop(tok, None)


def legacy_stats():
    with _legacy_slock:
        return {"streams": len(_legacy_streams),
                "live": sum(1 for v in _legacy_streams.values() if not v["kick"].is_set())}


def stats():
    """测试 / 排查用：现在有几条 SSE、几个长轮询在等。"""
    with _slock:
        return {"streams": len(_streams), "live": sum(1 for v in _streams.values() if not v["kick"].is_set()), "polls": _polls[0]}


# ---------------------------------------------------------------- 接口
def _agent_token(h):
    return str(h.headers.get("Authorization", "") or "").strip().lower().startswith("bearer ")


def _site_ok(h):
    site = h.headers.get("Sec-Fetch-Site", "")
    return site in ("", "same-origin", "none")


def handle_get(h, u, q):
    """GET /api/changes/stream（SSE）、GET /api/changes（长轮询）。handler 已查过登录（cookie 会话）。"""
    if _agent_token(h):   # Agent 令牌一律不给（Agent 有自己的接口，不需要页面实时更新）
        h.send_json({"ok": False, "msg": "unauthorized"}, 401)
        return
    if u.path == "/api/changes/stream":
        if not _site_ok(h):
            h.send_json({"ok": False, "msg": "forbidden"}, 403)
            return
        _stream(h, q)
        return
    if h.headers.get("X-WB") != "1" or not _site_ok(h):
        h.send_json({"ok": False, "msg": "forbidden"}, 403)
        return
    _poll(h, q)


def _event(rec):
    return ("id: %s.%d\ndata: %s\n\n" % (EPOCH, rec["seq"], json.dumps(rec, ensure_ascii=False))).encode("utf-8")


def _stream(h, q):
    tok = h.cookie("wb_sess")
    slot = _acquire_stream(_sess_key(tok))
    if slot is None:
        h._send(503, "application/json; charset=utf-8", b'{"ok":false,"msg":"busy"}', [("Retry-After", "15")])
        return
    sid, kick = slot
    seq, epoch = parse_since(q, h.headers)
    try:
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream; charset=utf-8")
        h.send_header("Cache-Control", "no-cache, no-transform")
        h.send_header("Connection", "keep-alive")
        h.send_header("X-Accel-Buffering", "no")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.end_headers()
        reset, items, cur = since(seq, epoch)
        hello = {"epoch": EPOCH, "seq": cur, "ping": PING}
        out = "retry: 3000\nevent: hello\ndata: %s\n\n" % json.dumps(hello)
        h.wfile.write(out.encode("utf-8"))
        if reset:
            h.wfile.write(("id: %s.%d\ndata: %s\n\n" % (EPOCH, cur, json.dumps({"reset": True, "epoch": EPOCH, "seq": cur}))).encode("utf-8"))
        for rec in items:
            h.wfile.write(_event(rec))
        h.wfile.flush()
        last = cur if (reset or seq is None) else max([seq] + [r["seq"] for r in items])
        t0 = last_ping = last_auth = time.time()
        while True:
            if kick.is_set():
                h.wfile.write(b'event: kicked\ndata: {"reason":"connection_limit"}\n\n')
                h.wfile.flush()
                break
            now = time.time()
            if now - t0 >= STREAM_MAX_AGE:
                break
            if now - last_auth >= SESSION_RECHECK:
                last_auth = now
                if not session_ok(tok):
                    break
            wait(last, TICK, kick)
            if kick.is_set():
                continue
            reset, items, cur = since(last, EPOCH)
            if reset:   # 一下子来了超过缓冲区的变更：让页面全量重读
                h.wfile.write(("id: %s.%d\ndata: %s\n\n" % (EPOCH, cur, json.dumps({"reset": True, "epoch": EPOCH, "seq": cur}))).encode("utf-8"))
                last = cur
                h.wfile.flush()
                last_ping = time.time()
            elif items:
                for rec in items:
                    h.wfile.write(_event(rec))
                last = items[-1]["seq"]
                h.wfile.flush()
                last_ping = time.time()
            if time.time() - last_ping >= PING:
                h.wfile.write(b": ping\n\n")
                h.wfile.flush()
                last_ping = time.time()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    except Exception as e:
        print("[changes] 推送出错：%r" % (e,), flush=True)
    finally:
        _release_stream(sid)
        h.close_connection = True


def _poll(h, q):
    seq, epoch = parse_since(q, None)
    try:
        wait_s = min(POLL_WAIT_MAX, max(0, int((q.get("wait") or ["0"])[0])))
    except (TypeError, ValueError):
        wait_s = 0
    reset, items, cur = since(seq, epoch)
    busy = False
    if seq is not None and not reset and not items and wait_s:
        with _slock:
            ok = _polls[0] < POLL_MAX
            if ok:
                _polls[0] += 1
            else:
                busy = True
        if ok:
            try:
                wait(seq, wait_s)
            finally:
                with _slock:
                    _polls[0] -= 1
            reset, items, cur = since(seq, epoch)
    out = {"ok": True, "epoch": EPOCH, "seq": cur, "items": items}
    if reset:
        out["reset"] = True
    if busy:
        out["busy"] = True
    h.send_json(out)


# ---- 跨模块引用（放文件末尾）----
from wbcore.auth import session_ok  # noqa: E402
