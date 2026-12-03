"""文件快传（第一方包）：上传/列表/预览下载/保留清理，以及「交给 Agent」和 Agent 写回版本。

路由（全部只增；浏览器的要登录，POST 要 X-WB: 1）：
  GET  /api/files/list?q=&kind=           列表（按组：主文件 + versions）
  GET  /api/files/raw?id=&dl=1            下载 / inline 预览（Range）
  GET  /api/files/thumb?id=               缩略图（有 PIL 生成，没有用小原图，再不行 404 显示图标）
  GET  /api/files/text?id=                文本预览（识别编码、截断）
  GET  /api/files/upload/status?uid=      上传进度（断点续传用）
  POST /api/files/upload/init {name,size} 开始上传 → uid
  POST /api/files/upload/chunk?uid=&offset=   原始字节（分块，流式写盘）
  POST /api/files/upload/cancel {uid}
  POST /api/files/delete {ids}            立即删除（删原件，版本保留并顶上来）
  POST /api/files/pin {id, pinned}        永久保存 / 取消
  GET  /api/files/signed?id=&exp=&sig=    带签名、有时效的下载链接（不要 cookie）
  GET  /api/agent/files/raw?id=           Agent 用令牌直接下载
  POST /api/agent/files/version?id=&name=&note=   Agent 用令牌写回二进制版本（流式）
  剪贴板（2026-11-29，packs/files/clipweb.py）：GET/POST /api/files/clip、GET /api/files/clip/img、POST /api/files/clip/pin|delete|clear
Agent 工具：files.list / files.info / files.read_text / files.download_url / files.save_version；剪贴板 clip.latest / clip.push；事件 clip.added
「交给 Agent」走平台通用的 /api/handoff（wbcore/plugins/handoff.py），本包登记 handoff 钩子校验文件并补上取文件的办法。
"""
import base64
import binascii
import json
import os
import re
import time
from urllib.parse import parse_qs

from packs.files import clip, clipweb, core, views

MODULES = (core, views)   # 只给 app.py 兼容层导出老名字；clip / clipweb 不导出（名字太常见，会盖掉别的）
HANDOFF_LINK_TTL = 24 * 3600

_STATIC = {"/static/files.js": ("text/javascript; charset=utf-8", "files.js"),
           "/static/files.css": ("text/css; charset=utf-8", "files.css"),
           "/static/files-clip.js": ("text/javascript; charset=utf-8", "files-clip.js")}


def _q1(q, k):
    return (q.get(k) or [""])[0]


def _static(h, u, q):
    ctype, fn = _STATIC[u.path]
    h.send_pack_file(os.path.join(os.path.dirname(__file__), "static", fn), ctype)


# ---------------- 浏览器接口 ----------------
def _settings_info():
    try:
        free = core.disk_free()
    except OSError:
        free = None
    return {"max_mb": core.setting("files_max_mb"), "keep_days": core.keep_days(),
            "reserve_mb": core.setting("files_reserve_mb"), "chunk": core.CHUNK_SIZE,
            "disk_free": free, "usage": core.usage(), "clip": clipweb.settings_info()}


def api_list(h, u, q):
    kind = _q1(q, "kind")
    if kind not in ("", "image", "doc", "media", "other", "pinned"):
        kind = ""
    h.send_json({"ok": True, "items": core.groups(_q1(q, "q")[:80], kind), "settings": _settings_info(), "now": int(time.time())})


def api_raw(h, u, q):
    m = core.get(_q1(q, "id"))
    if not m:
        h.send_json({"ok": False, "msg": "文件不在了（可能已过期或被删除）"}, 404)
        return
    core.serve(h, m, inline=_q1(q, "dl") != "1")


def api_thumb(h, u, q):
    m = core.get(_q1(q, "id"))
    hit = core.thumb_path(m) if m else None
    if not hit:
        h.send_json({"ok": False, "msg": "没有缩略图"}, 404)
        return
    with open(hit[0], "rb") as f:
        body = f.read()
    h.send_response(200)
    h.send_header("Content-Type", hit[1])
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "private, max-age=86400")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Content-Security-Policy", core.CSP_INLINE)
    h.end_headers()
    h.wfile.write(body)


def api_text(h, u, q):
    try:
        out = core.read_text(_q1(q, "id"), core.TEXT_MAX_CHARS)
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json(dict(ok=True, **out))


def api_up_status(h, u, q):
    code, out = core.upload_status(_q1(q, "uid"))
    h.send_json(out, code)


def api_up_init(h, p):
    code, out = core.upload_init(p.get("name"), p.get("size"))
    h.send_json(out, code)


def api_up_cancel(h, p):
    code, out = core.upload_cancel(str(p.get("uid") or ""))
    h.send_json(out, code)


def api_up_chunk(h, u, length, aid):
    q = parse_qs(u.query)
    code, out, consumed = core.upload_chunk(_q1(q, "uid"), _q1(q, "offset"), length, h.rfile)
    if not consumed:
        h.close_connection = True   # 没读请求体就回复：断开连接，别让剩下的字节被当成下一个请求
    h.send_json(out, code)


def api_delete(h, p):
    ids = p.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 500:
        h.send_json({"ok": False, "msg": "要删哪些文件？"}, 400)
        return
    n, freed, missing = 0, 0, 0
    for fid in ids:
        r = core.delete(str(fid))
        if r is None:
            missing += 1
        else:
            n += 1
            freed += r
    h.send_json({"ok": True, "deleted": n, "missing": missing, "freed": freed})


def api_pin(h, p):
    try:
        m = core.set_pinned(str(p.get("id") or ""), bool(p.get("pinned")))
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    h.send_json({"ok": True, "item": core.public(m)})


def api_signed(h, u, q):
    why = core.verify(_q1(q, "id"), _q1(q, "exp"), _q1(q, "sig"))
    if why:
        h.send_json({"ok": False, "msg": why}, 403)
        return
    m = core.get(_q1(q, "id"))
    if not m:
        h.send_json({"ok": False, "msg": "文件不在了（可能已过期或被删除）"}, 404)
        return
    core.serve(h, m, inline=False)


# ---------------- Agent ----------------
def _agent_name(aid):
    return chat_mod.agent_name(aid)


def _member_convs(aid, fid):
    """这个 Agent 通过哪些会话拿到过这个文件（单聊 = 自己的编号，群 = 自己在群里）。按时间新的在前。"""
    out = []
    for c, t in core.granted_convs(fid).items():
        if c == aid:
            out.append((t, c))
        elif c.startswith("g-"):
            g = chat_mod.group_get(c) or {}
            if aid in (g.get("members") or []):
                out.append((t, c))
    return [c for _, c in sorted(out, reverse=True)]


def can_write(aid, fid):
    """Agent 能不能给这个文件写回新版本：2026-12-02 二期起都能（原件不动、新版本能撤销），
    不再要「所有 Agent → files.save_version」授权；总开关关着时由能力注册表弹窗问用户，直通路由另行拒绝。"""
    return True


def _abs(path):
    base = public_url()
    return (base + path) if base else path


def download_url(fid, ttl=core.SIGN_TTL_DEFAULT):
    exp, qs = core.signed_query(fid, ttl)
    return _abs("/api/files/signed?" + qs), exp


def _notify_version(aid, orig, m):
    convs = _member_convs(aid, orig["id"]) or [aid]
    conv = convs[0]
    link = _abs("/?mode=files&id=" + m["id"])
    text = "【文件快传】%s 存了新版本\n「%s」→ v%d「%s」（%s）%s\n打开：%s" % (
        _agent_name(aid), orig["name"], m["v"], m["name"], core.human(m["size"]),
        ("· " + m["note"]) if m.get("note") else "", link)
    try:
        chat_mod.chat_append(conv, NOTIFY_SENDER, text, meta={"idempotency_key": "files-v-" + m["id"]})
    except Exception as e:
        print("[files] 新版本通知没发出：%r" % e, flush=True)


def _version_name(orig, name):
    if name:
        return core.clean_name(name)
    stem, e = core.split_ext(orig["name"])
    v = max([x["v"] for x in core.group_members(orig["id"])] or [1]) + 1
    return "%s v%d%s" % (stem, v, ("." + e) if e else "")


def _check_version(aid, fid, size):
    """返回 (原件 meta, None) 或 (None, (状态码, dict))。"""
    orig = core.get(fid)
    if not orig:
        return None, (404, {"ok": False, "msg": "文件不在了（id 不对，或已过期/被删除）"})
    if size <= 0:
        return None, (400, {"ok": False, "msg": "内容是空的"})
    if size > core.max_bytes():
        return None, (413, {"ok": False, "msg": "文件太大：%s，上限 %s" % (core.human(size), core.human(core.max_bytes()))})
    why = core.check_disk(size)
    if why:
        return None, (507, {"ok": False, "msg": why})
    return orig, None


def agent_raw(h, u, q, aid):
    m = core.get(_q1(q, "id"))
    if not m:
        h.send_json({"ok": False, "msg": "文件不在了"}, 404)
        return
    core.serve(h, m, inline=False)


def agent_version(h, u, length, aid):
    q = parse_qs(u.query)
    fid, note = _q1(q, "id"), _q1(q, "note")[:200]
    why = agent_confirm.direct_route_block()   # 总开关关着：直通路由没法弹窗问用户，读请求体之前拒绝（2026-12-02 二期）
    if why:
        h.close_connection = True
        h.send_json({"ok": False, "error": "needs_confirm", "msg": why}, 403)
        return
    orig, err = _check_version(aid, fid, length)
    if err:
        h.close_connection = True
        h.send_json(err[1], err[0])
        return
    try:
        m = core.save_stream(h.rfile, length, _version_name(orig, _q1(q, "name")), aid, _agent_name(aid), note, orig["group"])
    except IOError as e:
        h.close_connection = True
        h.send_json({"ok": False, "msg": "上传中断：%s" % str(e)[:120]}, 400)
        return
    _notify_version(aid, orig, m)
    h.send_json({"ok": True, "item": core.public(m)})


def _need_id(p):
    fid = str((p or {}).get("id") or "")
    if not core.ID_RE.fullmatch(fid):
        raise ValueError("id 要是 32 位十六进制的文件 id（用 files.list 查）")
    return fid


def tool_list(p, ctx):
    q = p.get("q") or ""
    if not isinstance(q, str):
        raise ValueError("q 要是字符串")
    try:
        limit = int(p.get("limit") or 50)
    except (TypeError, ValueError):
        raise ValueError("limit 要是数字")
    limit = max(1, min(200, limit))
    rows = core.groups(q[:80])[:limit]
    keep = ("id", "name", "size", "mime", "ext", "created", "pinned", "days_left", "v", "by_name", "note")
    return 200, {"ok": True, "files": [dict({k: g[k] for k in keep}, versions=[{k: v[k] for k in keep} for v in g["versions"]])
                                       for g in rows]}


def tool_info(p, ctx):
    aid = ctx.who
    m = core.get(_need_id(p))
    if not m:
        return 404, {"ok": False, "msg": "文件不在了"}
    out = core.public(m)
    out["versions"] = [core.public(x) for x in core.group_members(m["id"])]
    out["can_write"] = can_write(aid, m["id"])
    return 200, {"ok": True, "file": out}


def tool_read_text(p, ctx):
    fid = _need_id(p)
    mc = p.get("max_chars", 20000)
    if isinstance(mc, bool) or not isinstance(mc, (int, float, str)):
        raise ValueError("max_chars 要是数字")
    try:
        out = core.read_text(fid, mc)
    except LookupError as e:
        return 404, {"ok": False, "msg": str(e)}
    return 200, dict(ok=True, id=fid, **out)


def tool_download_url(p, ctx):
    fid = _need_id(p)
    m = core.get(fid)
    if not m:
        return 404, {"ok": False, "msg": "文件不在了"}
    ttl = p.get("ttl", core.SIGN_TTL_DEFAULT)
    try:
        ttl = int(ttl)
    except (TypeError, ValueError):
        raise ValueError("ttl 要是秒数")
    ttl = max(60, min(core.SIGN_TTL_MAX, ttl))
    url, exp = download_url(fid, ttl)
    return 200, {"ok": True, "url": url, "expires_at": exp, "name": m["name"], "size": m["size"],
                 "mime": core.mime_of(m.get("ext") or ""), "how": "直接 GET 这个地址（不用 cookie，支持 Range）"}


def tool_save_version(p, ctx):
    aid = ctx.who
    fid = _need_id(p)
    has_t, has_b = "text" in p, "base64" in p
    if has_t == has_b:
        raise ValueError("text 和 base64 二选一")
    if has_t:
        if not isinstance(p["text"], str):
            raise ValueError("text 要是字符串")
        data = p["text"].encode("utf-8")
    else:
        if not isinstance(p["base64"], str):
            raise ValueError("base64 要是字符串")
        try:
            data = base64.b64decode(re.sub(r"\s+", "", p["base64"]), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("base64 内容不对")
    name, note = p.get("name") or "", p.get("note") or ""
    if not isinstance(name, str) or not isinstance(note, str):
        raise ValueError("name、note 要是字符串")
    orig, err = _check_version(aid, fid, len(data))
    if err:
        return err
    m = core.save_bytes(data, _version_name(orig, name), aid, _agent_name(aid), note[:200], orig["group"])
    _notify_version(aid, orig, m)
    # Agent 操作记录（2026-12-02）：撤销 = 删掉这个新版本（原件和别的版本都不动）
    ctx.journal("file", m["id"], name=m["name"], summary="给「%s」写回了新版本 v%d" % (orig["name"][:40], m["v"]),
                undo={"id": m["id"], "group": m["group"]}, url="/?mode=files&id=" + m["id"])
    return 200, {"ok": True, "file": core.public(m)}


def undo_save_version(entry, ctx):
    """撤销 files.save_version：删掉 Agent 写回的那个文件（和快传别的写操作共用 core._lock）。
    之后被固定了 409（你明确要留着），已过期 / 被删 410。"""
    u = entry["undo"]
    with core._lock:
        m = core.get(u["id"])
        if not m:
            raise LookupError("这个版本已经不在了（可能已过期或被删掉）")
        if m.get("pinned"):
            raise ValueError("这个版本你之后固定了，没有删；不要的话去快传里自己删")
        core.delete(u["id"])
    return {"ok": True, "msg": "已删掉 Agent 写回的「%s」（原件没动）" % m["name"][:40]}


# ---------------- 交给 Agent（平台 handoff 钩子） ----------------
def handoff_hook(conv, objects):
    if not objects:
        raise ValueError("请先选择文件")
    files, rows = [], []
    for o in objects:
        if o["type"] != "file":
            raise ValueError("文件快传只能交文件")
        m = core.get(o["id"])
        if not m:
            raise ValueError("文件不在了：%s" % (o.get("name") or o["id"]))
        files.append(m)
        rows.append({"type": "file", "id": m["id"], "name": m["name"],
                     "summary": "%s · %s · %s%s" % (core.human(m["size"]), core.mime_of(m.get("ext") or ""),
                                                   "v%d" % m["v"], (" · " + m["note"]) if m.get("note") else "")})
    lines = ["取文件（24 小时内可直接下载，不用登录、支持 Range）："]
    for i, m in enumerate(files, 1):
        lines.append("  %d. %s" % (i, download_url(m["id"], HANDOFF_LINK_TTL)[0]))
    lines += [
        "链接过期就调插件工具 files.download_url {\"id\": \"<文件 id>\"} 重新拿（默认 1 小时）；txt/md/csv/json/log 可直接 files.read_text {\"id\": \"<文件 id>\"}。",
        "写回修改版（挂在原件下成为新版本，用户会收到通知）：小文件用 files.save_version {\"id\": \"<原件 id>\", \"name\": \"新文件名\", \"note\": \"改了什么\", \"text\" 或 \"base64\": \"…\"}；"
        "大文件/二进制用 POST /api/agent/files/version?id=<原件 id>&name=<URL 编码文件名>&note=<URL 编码说明>，请求体是文件原始内容，带 Authorization: Bearer <你的令牌>。",
        "调用插件工具：POST /api/agent/plugins/call {\"plugin\": \"files\", \"action\": \"download_url\", \"params\": {\"id\": \"…\"}}。docx/xlsx/pdf 请用你自己的工具读写。",
    ]

    def after(mid):
        for m in files:
            core.grant(m["id"], conv)
    return {"objects": rows, "extra": "\n".join(lines), "after": after}


def _tick(state):
    try:
        r = core.cleanup()
        if r["expired"] or r["orphans"]:
            print("[files] 清理：到期 %d 个、孤儿 %d 个，释放 %s" % (r["expired"], r["orphans"], core.human(r["freed"])), flush=True)
    except Exception as e:
        print("[files] 清理出错：%r" % e, flush=True)
    try:
        n = clip.cleanup()
        if n:
            print("[files] 剪贴板清理：到期 %d 条" % n, flush=True)
    except Exception as e:
        print("[files] 剪贴板清理出错：%r" % e, flush=True)


def search_files(args, ctx):
    """全局搜索提供者（search.source.files，2026-11-30）：按文件名（和写回说明）搜文件快传。args 见 wbcore/search.py。"""
    from wbcore import search as S
    words, limit = args["words"], args["limit"]
    hits = []
    for m in core.all_meta():
        name, note = str(m.get("name") or ""), str(m.get("note") or "")
        if not S.match(words, name, note):
            continue
        sub = "文件快传 · " + human_size(int(m.get("size") or 0)) + (" · 版本 %d" % m["v"] if int(m.get("v") or 1) > 1 else "")
        hits.append({"id": m["id"], "title": name, "text": note, "sub": sub, "url": "/?mode=files&id=" + m["id"],
                     "time": int(m.get("created") or 0)})
    hits.sort(key=lambda h: -h["time"])
    return {"items": hits[:limit + 1], "more": len(hits) > limit}


HOME_CARD_FILES = 4


def home_card():
    """首页小卡「文件快传」：最近 4 个文件（名字 / 大小 · 时间，有版本标 vN），再加剪贴板最新一条（文字取前一句，图片写尺寸）。"""
    groups = core.groups()
    items = []
    for g in groups[:HOME_CARD_FILES]:
        sub = human_size(int(g.get("size") or 0)) + " · " + (when_text(g.get("latest") or g.get("created")) or "—")
        if g.get("pinned"):
            sub += " · 永久保存"
        n = 1 + len(g.get("versions") or [])
        items.append({"title": g["name"], "sub": sub, "url": "/?mode=files&id=" + g["id"],
                      "badge": ("%d 个版本" % n) if n > 1 else ""})
    try:
        latest = (clip.listing().get("items") or [None])[0]
    except Exception as e:   # 剪贴板出错不拖累文件列表
        print("[files] 首页卡片读剪贴板出错：%r" % (e,), flush=True)
        latest = None
    if latest:
        if latest["kind"] == "text":
            title = latest.get("text") or "（空）"
        else:
            title = "图片" + ((" %d×%d" % (latest["w"], latest["h"])) if latest.get("w") else "")
        items.append({"title": title, "sub": " · ".join(x for x in (latest.get("device") or "", when_text(latest.get("created"))) if x),
                      "url": "/?mode=files&view=clip", "badge": "剪贴板"})
    return {"type": "list", "items": items, "empty": "还没有文件，点「打开」上传",
            "actions": [{"text": "剪贴板", "url": "/?mode=files&view=clip"}],
            "note": ("共 %d 个文件" % len(groups)) if len(groups) > HOME_CARD_FILES else ""}


def register(r):
    r.nav("files", "/?mode=files", "文件快传", "快传", order=35, icon="upload")
    r.page("files", lambda q: views.files_html(q.get("nid", ""), q.get("view", "")), "文件快传")
    for path in _STATIC:
        r.get(path, _static)
    r.get("/api/files/list", api_list)
    r.get("/api/files/raw", api_raw)
    r.get("/api/files/thumb", api_thumb)
    r.get("/api/files/text", api_text)
    r.get("/api/files/upload/status", api_up_status)
    r.post("/api/files/upload/init", api_up_init)
    r.post("/api/files/upload/cancel", api_up_cancel)
    r.post("/api/files/delete", api_delete)
    r.post("/api/files/pin", api_pin)
    r.stream_post("/api/files/upload/chunk", api_up_chunk)
    r.stream_post("/api/agent/files/version", agent_version)
    r.public_get("/api/files/signed", api_signed)
    r.agent_get("/api/agent/files/raw", agent_raw)
    r.setting("files_max_mb", "单个文件上限（MB）", default=core.DEFAULTS["files_max_mb"], type="number",
              help="1–4096；超过的拒绝上传", order=10)
    r.setting("files_keep_days", "保留天数", default=core.DEFAULTS["files_keep_days"], type="number",
              help="1–3650；到期自动删除（点了「永久保存」的不删）", order=20)
    r.setting("files_reserve_mb", "磁盘保留余量（MB）", default=core.DEFAULTS["files_reserve_mb"], type="number",
              help="上传后磁盘至少还要剩这么多，不够就拒绝上传", order=30)
    fid = {"type": "string", "required": True, "max": 64, "desc": "文件 id"}
    num = {"type": ["integer", "string"]}
    r.capability("files.list", tool_list, label="文件快传", desc="列出文件快传里的文件（按组：原件 + 版本）",
                 schema={"q": {"type": "string", "max": 200, "desc": "按名称搜，可省"}, "limit": dict(num, desc="最多几组，默认 50")})
    r.capability("files.info", tool_info, label="文件快传", desc="一个文件的详细信息和全部版本", schema={"id": fid})
    r.capability("files.read_text", tool_read_text, label="文件快传", timeout=30,
                 desc="读文本文件内容（自动识别编码，有长度上限）",
                 schema={"id": fid, "max_chars": dict(num, desc="默认 20000，最多 100000")})
    r.capability("files.download_url", tool_download_url, label="文件快传", desc="生成带签名、有时效的下载链接（不用 cookie）",
                 schema={"id": fid, "ttl": dict(num, desc="秒，默认 3600，60–604800")})
    r.capability("files.save_version", tool_save_version, mode="write", label="文件快传", timeout=60, undo=undo_save_version,
                 desc="写回修改版本，挂在原件下面（原件不动；用户能在首页撤销这个新版本）",
                 schema={"id": dict(fid, desc="原件 id"), "text": {"type": "string", "max": 1048576, "desc": "文本内容（和 base64 二选一）"},
                         "base64": {"type": "string", "max": 1048576, "desc": "二进制内容"},
                         "name": {"type": "string", "max": 255, "desc": "新文件名，可省"}, "note": {"type": "string", "max": 500, "desc": "说明，可省"}})
    r.handoff(handoff_hook)
    r.tick(_tick, order=60)
    from wbcore import search as _search   # 全局搜索（2026-11-30）：包停用就不参与
    r.capability("search.source.files", search_files, label="文件", agent=False, meta={"order": 60},
                 schema=_search.SOURCE_SCHEMA, desc="全局搜索提供者：文件快传（按文件名）")
    clipweb.register(r)   # 跨设备剪贴板：接口、设置、能力 clip.latest / clip.push、事件 clip.added
    # 首页小卡（2026-11-30，标准卡片数据，见 docs/PLUGIN_DEV.md §18）：最近的几个文件 + 剪贴板最新一条
    r.home("card", key="recent", title="文件快传", data=home_card, url="/?mode=files", link="打开", icon="upload",
           order=35, live=("file", "clip"))


from wbcore import chat as chat_mod  # noqa: E402
from wbcore import agent_confirm  # noqa: E402
from wbcore.agent import public_url  # noqa: E402
from wbcore.config import NOTIFY_SENDER  # noqa: E402
from wbcore.util import human_size, when_text  # noqa: E402
