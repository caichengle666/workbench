"""随手记（第一方包）：灵感/心得/日记/文章/工作记录，Markdown 编辑与预览、图片、标签、搜索、归档；
单篇公开分享（/n/<token>，可带一首 Navidrome 配乐）；交给 Agent、Agent 写回新版本。

「工作记录」分类就是内核原有的工作记录档案（work_records.json，同一把锁、同一份数据）；旧页面 /?mode=records、
/api/work-records*、/api/agent/data?name=work_records 一律不动。首页旧「随手记」卡片（/api/notes*，一句话便签）也不动，
所以本包接口用 /api/jot/* 前缀，避免和 /api/notes/* 撞。

浏览器接口（登录 cookie；POST 要 X-WB: 1）：
  GET  /api/jot/list?cat=&q=&tag=&month=&limit=&offset=     列表（摘要）+ 各分类数量、标签、按月归档
  GET  /api/jot/get?id=                                     一篇全文（含版本摘要、分享状态）
  GET  /api/jot/diff?id=&vid=                               当前正文 vs 某个版本
  GET  /api/jot/img?id=                                     图片（登录后）
  GET  /api/jot/status                                      音源/公众号/写回开关/正式地址
  POST /api/jot/save        {id?, cat, title, body, tags, date, rev?, fields?}   （流式读，≤1.5MB）
  POST /api/jot/render      {body}  → {html}                编辑器预览（和公开页同一个渲染器）
  POST /api/jot/img/upload?owner=   原始字节                 粘贴/上传图片 → {id, url, markdown}
  POST /api/jot/delete      {id}
  POST /api/jot/share       {id, on, regen?, confirm_work?}  公开链接（工作记录要 confirm_work）
  POST /api/jot/song        {id, song|null}                  配乐
  POST /api/jot/cover       {id, img}                        分享封面（空 = 自动）
  POST /api/jot/version/adopt  {id, vid, rev}   /api/jot/version/delete {id, vid}
  GET  /api/jot/cats                                        分类（有序）+ 每类篇数：{cats:[{id,name,count,fixed}], max}
  POST /api/jot/cats  {action: add {name} | rename {id,name} | move {id,delta:±1} | order {ids} | delete {id,to?}}
                      新分类 id 服务端生成（c-<8 位>）；work 可改名不可删、文章不能搬进搬出；删的分类下有文章必须给 to
  GET  /api/jot/tags                                        全部标签和篇数（含工作记录）：{tags:[[tag,n],…]}
  POST /api/jot/tags  {action: rename {tag,to} | delete {tag}}   改名（to 已存在 = 合并）/ 从所有文章里去掉
插入音视频/嵌入/代码（2026-11-28，只增）：
  POST /api/jot/media/init  {kind: audio|video, name, size, owner?}  → {uid, chunk}（扩展名/大小/磁盘余量先查）
  POST /api/jot/media/chunk?uid=&offset=   原始字节（≤16MB/块，流式写盘；收齐后按文件头校验）→ 最后一块返回 {id, url, markdown}
  GET  /api/jot/media/status?uid=          → {received, size}（失败重试从这里续传）
  GET  /api/jot/media?id=                  音视频（登录后，Range）
  POST /api/jot/embed       {url}          → {embed:{provider,name,id,embed,audio,canon}}（白名单解析，给插入弹窗预览用）
公开（不要登录）：/n/<token>、/n/<token>/img/<id>、/n/<token>/audio、/n/<token>/art、/n/<token>/media/<id>、
  /n/<token>/song/<曲目 id>、/n/-/cover.png（见 public.py）
Agent（Bearer）：工具 notes.list / search / read / save_version / create；大内容走 POST /api/agent/jot/version?id=、
  /api/agent/jot/create（JSON，≤1.5MB）。公开分享不开放给 Agent。
"""
import json
import os
import re
from urllib.parse import parse_qs, quote

from packs.notes import core, embed, md, media, music, public, views, wechat

MODULES = (core, embed, md, media, music, public, views, wechat)

_STATIC = {"/static/notes.js": ("text/javascript; charset=utf-8", "notes.js"),
           "/static/notes.css": ("text/css; charset=utf-8", "notes.css"),
           "/static/qrcode.js": ("text/javascript; charset=utf-8", "qrcode.js"),
           "/static/notes-code.js": ("text/javascript; charset=utf-8", "notes-code.js")}

def templates():
    """交给 Agent 的模板：「整理成工作周报」里的分类按当前配置写（分类能改名、能删）。"""
    out = []
    cid = core.default_note_cat()
    for name, text in TEMPLATES:
        if "notes.create" in text and cid:
            text = text.replace("新建一篇「文章」草稿", "新建一篇「%s」草稿（cat 用 \"%s\"）" % (core.cat_name(cid), cid))
        out.append([name, text])
    return out


TEMPLATES = [
    ["扩写成文章", "请把这篇扩写成一篇结构完整的文章（有小标题、过渡自然、保留我的原意和关键细节），写回成新版本。"],
    ["润色", "请润色这篇：改正错别字和病句，语气自然，意思不变，写回成新版本，并在说明里列出主要改动。"],
    ["起标题", "请给这篇起一个贴切、有吸引力的标题（写回新版本时放在 title 里，正文不变）。"],
    ["打标签", "请给这篇打 3–6 个标签（写回新版本时放在 tags 里，正文不变）。"],
    ["整理成工作周报", "请把这些工作记录整理成一份工作周报（本周完成、进行中、问题与风险、下周计划），用 notes.create 新建一篇「文章」草稿。"],
    ["翻译并写回", "请把这篇翻译成英文，保留 Markdown 格式，写回成新版本。"],
]


def _q1(q, k):
    return (q.get(k) or [""])[0]


def _static(h, u, q):
    ctype, fn = _STATIC[u.path]
    h.send_pack_file(os.path.join(os.path.dirname(__file__), "static", fn), ctype)


def _read_json_body(h, length):
    """stream_post 用：读 JSON 请求体（≤ REQ_MAX）。返回 dict 或 None（已回复错误）。"""
    if length <= 0:
        h.send_json({"ok": False, "msg": "缺内容"}, 400)
        return None
    if length > core.REQ_MAX:
        h.close_connection = True
        h.send_json({"ok": False, "msg": "内容太大（请求最多 %d KB）" % (core.REQ_MAX // 1024)}, 413)
        return None
    raw = h.rfile.read(length)
    try:
        p = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        h.send_json({"ok": False, "msg": "bad json"}, 400)
        return None
    if not isinstance(p, dict):
        h.send_json({"ok": False, "msg": "要传 JSON 对象"}, 400)
        return None
    return p


# ---------------- 给浏览器的样子 ----------------
def share_info(it, base=""):
    sh = it.get("share") or {}
    if not sh.get("on"):
        return {"on": False}
    return {"on": True, "url": (base or _base()) + "/n/" + sh["token"], "views": int(sh.get("views") or 0),
            "last": int(sh.get("last") or 0), "at": int(sh.get("at") or 0)}


def _base():
    return public_url() or ""


def vsum(v):
    return {"vid": v["vid"], "by": v.get("by"), "by_name": v.get("by_name") or "", "note": v.get("note") or "",
            "at": v.get("at") or 0, "title": v.get("title"), "tags": v.get("tags"), "chars": len(v.get("body") or "")}


def full(it, base=""):
    out = {k: it.get(k) for k in ("id", "kind", "cat", "title", "body", "tags", "date", "created", "updated", "rev",
                                  "by", "by_name", "draft", "song", "fields", "cover")}
    out["cat_name"] = core.cat_name(it["cat"])
    out["share"] = share_info(it, base)
    out["versions"] = [vsum(v) for v in it.get("versions") or []]
    out["images"] = core.item_images(it)
    cid, chosen = core.cover_for(it)
    out["cover_auto"] = cid if not chosen else ""
    return out


# ---------------- 浏览器接口 ----------------
def api_list(h, u, q):
    cat = _q1(q, "cat")
    cmap = core.cat_map()
    if cat and cat not in cmap:
        cat = ""
    try:
        limit = max(1, min(200, int(_q1(q, "limit") or 50)))
        offset = max(0, min(1000000, int(_q1(q, "offset") or 0)))
    except ValueError:
        h.send_json({"ok": False, "msg": "分页参数不对"}, 400)
        return
    month = _q1(q, "month")
    if month and not (len(month) == 7 and month[4] == "-" and month.replace("-", "").isdigit()):
        month = ""
    wf = {}
    if cat == core.WORK:   # 工作记录筛选（补齐旧档案）：客户/项目、工作分类、日期范围、提醒
        wf = {"customer": _q1(q, "customer")[:120], "sub": _q1(q, "sub")[:40], "due": _q1(q, "due")}
        if wf["due"] not in core.WR_DUE:
            wf["due"] = ""
        for k in ("from", "to"):
            v = _q1(q, k)
            wf[k] = v if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v or "") else ""
    out = core.query(cat, _q1(q, "q")[:120], _q1(q, "tag")[:core.TAG_LEN], month, limit, offset, wf)
    h.send_json(dict(ok=True, cats=[[k, v] for k, v in cmap.items()], **out))


def api_get(h, u, q):
    it = core.get_item(_q1(q, "id"))
    if not it:
        h.send_json({"ok": False, "msg": "这篇不在了（可能已删除）"}, 404)
        return
    h.send_json({"ok": True, "item": full(it)})


def api_diff(h, u, q):
    it = core.get_item(_q1(q, "id"))
    if not it:
        h.send_json({"ok": False, "msg": "这篇不在了"}, 404)
        return
    v = core.find_version(it, _q1(q, "vid"))
    if not v:
        h.send_json({"ok": False, "msg": "这个版本不在了"}, 404)
        return
    h.send_json(dict(ok=True, version=dict(vsum(v), body=v["body"]), **core.diff(it, v)))


def api_img(h, u, q):
    m = core.img_meta(_q1(q, "id"))
    if not m or core.is_media(m):
        h.send_json({"ok": False, "msg": "图片不在了"}, 404)
        return
    with open(core.img_path(m["id"]), "rb") as f:
        body = f.read()
    h.send_response(200)
    h.send_header("Content-Type", m["mime"])
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "private, max-age=86400")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
    h.end_headers()
    h.wfile.write(body)


def api_status(h, u, q):
    h.send_json({"ok": True, "music": music.configured(), "wechat": wechat.configured(),
                 "public_url": _base(), "templates": templates(), "limits": {"body": core.BODY_MAX, "title": core.TITLE_MAX,
                 "tags": core.TAGS_MAX, "img_mb": core.IMG_MAX // 1024 // 1024, "work_body": 8000,
                 "audio_mb": media.AUDIO_MAX // 1024 // 1024, "video_mb": media.VIDEO_MAX // 1024 // 1024}})


def api_save(h, u, length, aid):
    p = _read_json_body(h, length)
    if p is None:
        return
    try:
        it = core.save(p)
    except core.Conflict as e:
        h.send_json({"ok": False, "conflict": True, "msg": "这篇在别的窗口或设备上改过了", "item": full(e.item)}, 409)
        return
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json({"ok": True, "item": full(it)})


def _app_resolver(src):
    m = core.IMG_URL_RE.fullmatch((src or "").strip())
    if not m:
        return None
    im = core.img_meta(m.group(1))
    return core.img_url(m.group(1)) if im and not core.is_media(im) else None


def _app_media(kind, r):
    """编辑预览里的音视频：上传的走 /api/jot/media，曲库的走播放器现有的 /api/player/stream（登录后）。"""
    if r[0] == "upload":
        m = media.meta(r[1])
        return media.media_url(r[1]) if m and m.get("kind") == kind else None
    if r[0] == "song":
        return "/api/player/stream?id=" + quote(r[1], safe="")
    return None


def api_render(h, u, length, aid):
    p = _read_json_body(h, length)
    if p is None:
        return
    body = p.get("body")
    if not isinstance(body, str):
        h.send_json({"ok": False, "msg": "body 要是文字"}, 400)
        return
    html, _ = md.render(core.clean_text(body, core.BODY_MAX), _app_resolver, media_resolver=_app_media)
    h.send_json({"ok": True, "html": html})


# ---------------- 插入音视频 / 嵌入 ----------------
def api_media(h, u, q):
    m = media.meta(_q1(q, "id"))
    if not m:
        h.send_json({"ok": False, "msg": "文件不在了"}, 404)
        return
    media.serve(h, m)


def api_media_init(h, p):
    code, out = media.init(p)
    h.send_json(out, code)


def api_media_status(h, u, q):
    code, out = media.status(_q1(q, "uid"))
    h.send_json(out, code)


def api_media_chunk(h, u, length, aid):
    q = parse_qs(u.query)
    try:
        offset = int(_q1(q, "offset") or "0")
    except ValueError:
        offset = -1
    if offset < 0:
        h.close_connection = True
        h.send_json({"ok": False, "msg": "offset 不对"}, 400)
        return
    code, out, close = media.chunk(_q1(q, "uid"), offset, length, h.rfile)
    if close:
        h.close_connection = True
    h.send_json(out, code)


def api_embed(h, p):
    e = embed.parse(p.get("url") if isinstance(p.get("url"), str) else "")
    if not e:
        h.send_json({"ok": False, "msg": "认不出这个链接。支持 B 站、YouTube、腾讯视频、优酷、网易云音乐、QQ 音乐的完整播放页链接（短链请先在浏览器里打开，复制地址栏的完整链接）"}, 400)
        return
    h.send_json({"ok": True, "embed": {k: e[k] for k in ("provider", "name", "id", "embed", "audio", "canon")}})


def api_img_upload(h, u, length, aid):
    q = parse_qs(u.query)
    owner = _q1(q, "owner")
    if owner and not core.get_item(owner):
        owner = ""
    try:
        m = core.img_save_stream(h.rfile, length, owner or None)
    except OverflowError as e:
        h.close_connection = True
        h.send_json({"ok": False, "msg": str(e)}, 413)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    except IOError as e:
        h.close_connection = True
        h.send_json({"ok": False, "msg": "上传中断：%s" % str(e)[:80]}, 400)
        return
    url = core.img_url(m["id"])
    h.send_json({"ok": True, "id": m["id"], "url": url, "markdown": "![](%s)" % url, "mime": m["mime"], "size": m["size"]})


def api_delete(h, p):
    try:
        ok = core.delete(str(p.get("id") or ""))
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json({"ok": True, "deleted": bool(ok)} if ok else {"ok": False, "msg": "这篇不在了"}, 200 if ok else 404)


def _side_api(h, fn):
    try:
        it = fn()
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    except PermissionError as e:
        h.send_json({"ok": False, "need_confirm": True, "msg": str(e)}, 409)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json({"ok": True, "item": full(it)})


def api_share(h, p):
    iid = str(p.get("id") or "")
    _side_api(h, lambda: core.share_set(iid, bool(p.get("on")), bool(p.get("regen")), p.get("confirm_work") is True))


def api_song(h, p):
    iid = str(p.get("id") or "")
    _side_api(h, lambda: core.set_song(iid, p.get("song")))


def api_cover(h, p):
    iid = str(p.get("id") or "")
    _side_api(h, lambda: core.set_cover(iid, p.get("img")))


def api_adopt(h, p):
    try:
        it = core.adopt_version(str(p.get("id") or ""), str(p.get("vid") or ""), p.get("rev"))
    except core.Conflict as e:
        h.send_json({"ok": False, "conflict": True, "msg": "这篇刚刚改过了，先刷新再采用", "item": full(e.item)}, 409)
        return
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json({"ok": True, "item": full(it)})


def api_vdel(h, p):
    iid, vid = str(p.get("id") or ""), str(p.get("vid") or "")
    _side_api(h, lambda: core.delete_version(iid, vid))


# ---------------- 分类 / 标签管理 ----------------
def _cats_out(cats=None):
    counts = core.cat_counts()
    cats = cats if cats is not None else core.load_cats()
    return [{"id": c["id"], "name": c["name"], "count": counts.get(c["id"], 0), "fixed": c["id"] == core.WORK} for c in cats]


def api_cats(h, u, q):
    h.send_json({"ok": True, "cats": _cats_out(), "max": core.CATS_MAX, "name_max": core.CAT_NAME_LEN})


def api_cats_post(h, p):
    act = p.get("action")
    cid = p.get("id")
    extra = {}
    try:
        if cid is not None and not isinstance(cid, str):
            raise ValueError("id 要是文字")
        if act == "add":
            cats, new = core.cats_add(p.get("name"))
            extra["id"] = new
        elif act == "rename":
            cats = core.cats_rename(cid or "", p.get("name"))
        elif act == "move":
            try:
                delta = int(p.get("delta"))
            except (TypeError, ValueError):
                delta = 0
            if delta not in (-1, 1):
                raise ValueError("delta 要是 -1 或 1")
            cats = core.cats_move(cid or "", delta)
        elif act == "order":
            cats = core.cats_order(p.get("ids"))
        elif act == "delete":
            to = p.get("to") or ""
            if not isinstance(to, str):
                raise ValueError("to 要是分类 id")
            cats, n = core.cats_delete(cid or "", to)
            extra["moved"] = n
        else:
            raise ValueError("action 只能是 add/rename/move/order/delete")
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json(dict(ok=True, cats=_cats_out(cats), **extra))


def api_tags(h, u, q):
    h.send_json({"ok": True, "tags": core.tags_all()})


def api_tags_post(h, p):
    act = p.get("action")
    try:
        if act == "rename":
            if not isinstance(p.get("to"), str):
                raise ValueError("to（新标签名）必填")
            n = core.tags_change(p.get("tag"), p["to"])
        elif act == "delete":
            n = core.tags_change(p.get("tag"), None)
        else:
            raise ValueError("action 只能是 rename/delete")
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json({"ok": True, "changed": n, "tags": core.tags_all()})


# ---------------- Agent ----------------
def _agent_name(aid):
    return chat_mod.agent_name(aid)


def _member_convs(aid, it):
    out = []
    for c, t in (it.get("grants") or {}).items():
        if c == aid:
            out.append((t, c))
        elif c.startswith("g-"):
            g = chat_mod.group_get(c) or {}
            if aid in (g.get("members") or []):
                out.append((t, c))
    return [c for _, c in sorted(out, reverse=True)]


def can_write(aid, it):
    """Agent 能不能给这篇写回新版本：2026-12-02 二期起都能（原文保留、新版本能撤销），
    不再要「所有 Agent → notes.save_version」授权；总开关关着时由能力注册表弹窗问用户，直通路由另行拒绝。"""
    return True


def _link(item_id, view=""):
    b = _base()
    path = "/?mode=notes&id=" + item_id + (("&view=" + view) if view else "")
    return (b + path) if b else path


def _notify(aid, conv, text, key):
    try:
        chat_mod.chat_append(conv, NOTIFY_SENDER, text, meta={"idempotency_key": key})
    except Exception as e:
        print("[notes] 通知没发出：%r" % e, flush=True)


def _need_id(p):
    iid = str((p or {}).get("id") or "")
    if not core.kind_of(iid):
        raise ValueError("id 要是随手记的 id（32 位十六进制，工作记录是 wr-<32 位十六进制>；用 notes.list 查）")
    return iid


def _agent_row(it):
    s = core.summary(it)
    s.pop("views", None)
    return s


def tool_list(p, ctx):
    cat = p.get("cat") or ""
    cmap = core.cat_map()
    if cat and cat not in cmap:
        raise ValueError("cat 只能是 " + "/".join(cmap) + "（分类 id，名字见返回的 cats）")
    for k in ("q", "tag", "month"):
        if p.get(k) is not None and not isinstance(p.get(k), str):
            raise ValueError("%s 要是字符串" % k)
    try:
        limit = max(1, min(200, int(p.get("limit") or 50)))
        offset = max(0, int(p.get("offset") or 0))
    except (TypeError, ValueError):
        raise ValueError("limit/offset 要是数字")
    r = core.query(cat, (p.get("q") or "")[:120], (p.get("tag") or "")[:core.TAG_LEN], (p.get("month") or "")[:7], limit, offset)
    for x in r["items"]:
        x.pop("views", None)
    return 200, {"ok": True, "total": r["total"], "items": r["items"], "counts": r["counts"], "tags": r["tags"][:20],
                 "months": r["months"][:24], "cats": [[k, v] for k, v in cmap.items()]}


def tool_search(p, ctx):
    q = p.get("q")
    if not isinstance(q, str) or not q.strip():
        raise ValueError("q（搜索词）必填")
    return tool_list(dict(p, q=q), ctx)


def tool_read(p, ctx):
    aid = ctx.who
    it = core.get_item(_need_id(p))
    if not it:
        return 404, {"ok": False, "msg": "这篇不在了"}
    out = {k: it.get(k) for k in ("id", "kind", "cat", "title", "body", "tags", "date", "created", "updated", "rev",
                                  "draft", "fields")}
    out["cat_name"] = core.cat_name(it["cat"])
    out["shared"] = bool((it.get("share") or {}).get("on"))
    out["song"] = (it.get("song") or {}).get("title") if it.get("song") else ""
    out["versions"] = [vsum(v) for v in it.get("versions") or []]
    out["can_write"] = can_write(aid, it)
    out["media"] = media.describe(it)     # 正文里插入的音视频/嵌入，可读文字（2026-11-28 新增字段）
    return 200, {"ok": True, "note": out}


def _save_version(aid, p):
    iid = _need_id(p)
    if not isinstance(p.get("body"), str) or not p["body"].strip():
        raise ValueError("body（新版本正文，Markdown 文字）必填")
    it = core.get_item(iid)
    if not it:
        return 404, {"ok": False, "msg": "这篇不在了"}
    try:
        it2, v = core.add_version(iid, p, aid, _agent_name(aid))
    except OverflowError as e:
        return 409, {"ok": False, "msg": str(e)}
    except LookupError as e:
        return 404, {"ok": False, "msg": str(e)}
    convs = _member_convs(aid, it) or [aid]
    _notify(aid, convs[0], "【随手记】%s 写回了新版本\n「%s」%s\n原文保留，打开对比后可以采用或删除：%s" % (
        _agent_name(aid), it.get("title") or md.plain(it.get("body") or "", 20) or "无标题",
        ("· " + v["note"]) if v.get("note") else "", _link(iid, "versions")), "notes-v-" + v["vid"])
    return 200, {"ok": True, "id": iid, "version": vsum(v), "msg": "已存成新版本，原文没动，用户会收到通知"}


def _title_of(it):
    return it.get("title") or md.plain(it.get("body") or "", 20) or "无标题"


def tool_save_version(p, ctx):
    code, out = _save_version(ctx.who, p)
    if code == 200:   # Agent 操作记录（2026-12-02）：撤销 = 删掉这个新版本（原文本来就没动）
        it = core.get_item(out["id"]) or {}
        v = core.find_version(it, out["version"]["vid"]) or {}
        ctx.journal("note", out["id"], name=_title_of(it), summary="给随手记「%s」写回了一个新版本" % _title_of(it)[:40],
                    undo={"id": out["id"], "vid": out["version"]["vid"], "rev": str(v.get("base_rev", it.get("rev", "")))},
                    url="/?mode=notes&id=%s&view=versions" % out["id"])
    return code, out


def _create(aid, p):
    cat = p.get("cat") or core.default_note_cat()
    nc = core.note_cats()
    if cat not in nc:
        raise ValueError("cat 只能是 %s（分类 id；工作记录请用户自己记）" % "/".join(
            "%s=%s" % (k, core.cat_name(k)) for k in nc))
    for k in ("title", "body"):
        if p.get(k) is not None and not isinstance(p.get(k), str):
            raise ValueError("%s 要是字符串" % k)
    if not core.create_allowed(aid):
        return 429, {"ok": False, "msg": "今天新建的草稿太多了（每天最多 %d 篇）" % core.CREATE_PER_DAY}
    it = core.save({"cat": cat, "title": p.get("title") or "", "body": p.get("body") or "", "tags": p.get("tags"),
                    "date": p.get("date") or ""}, by="agent", by_name=_agent_name(aid))
    _notify(aid, aid, "【随手记】%s 新建了一篇草稿「%s」（%s）\n打开：%s" % (
        _agent_name(aid), it.get("title") or md.plain(it.get("body") or "", 20), core.cat_name(cat), _link(it["id"])),
        "notes-c-" + it["id"])
    core.grant(it["id"], aid)
    return 200, {"ok": True, "id": it["id"], "msg": "已新建草稿（不公开），用户会收到通知"}


def tool_create(p, ctx):
    code, out = _create(ctx.who, p)
    if code == 200:   # 撤销 = 删掉这篇（随手记没有回收站；只在建好以后没人改过、没有新版本、没分享时才删）
        it = core.get_item(out["id"]) or {}
        ctx.journal("note", out["id"], name=_title_of(it), summary="新建随手记「%s」" % _title_of(it)[:40],
                    undo={"id": out["id"], "rev": 1}, url="/?mode=notes&id=" + out["id"])
    return code, out


def undo_create(entry, ctx):
    """撤销 notes.create（2026-12-02）：和别的写操作共用 core._lock，查完再删，中间不会被插进来。"""
    u = entry["undo"]
    with core._lock:
        it = core.note_load(u["id"])
        if not it:
            raise LookupError("这篇已经不在了（可能你已经删了）")
        if str(it.get("rev")) != str(u["rev"]) or it.get("versions"):
            raise ValueError("这篇你之后又改过（或有了新版本），没有删；不要的话去随手记里自己删")
        if (it.get("share") or {}).get("on"):
            raise ValueError("这篇已经公开分享了，没有删；不要的话先关掉分享再删")
        core.delete(u["id"])
    return {"ok": True, "msg": "已删掉 Agent 新建的「%s」" % _title_of(it)[:40]}


def undo_save_version(entry, ctx):
    """撤销 notes.save_version：删掉 Agent 写回的那个版本。已经被采用（原文跟着变了）409，版本被删了 410。"""
    u = entry["undo"]
    with core._lock:
        it = core.get_item(u["id"])
        if not it:
            raise LookupError("这篇已经不在了（可能你已经删了）")
        if not core.find_version(it, u["vid"]):
            if str(it.get("rev")) != str(u["rev"]):
                raise ValueError("这个版本你已经采用了（或之后又改过原文），没有动；需要的话去「历史版本」里挑")
            raise LookupError("这个版本已经被删掉了")
        core.delete_version(u["id"], u["vid"])
    return {"ok": True, "msg": "已删掉 Agent 给「%s」写回的版本，原文没动" % _title_of(it)[:40]}


def _agent_stream(fn, with_id):
    def run(h, u, length, aid):
        why = agent_confirm.direct_route_block()   # 总开关关着：直通路由没法弹窗问用户，读请求体之前拒绝（2026-12-02 二期）
        if why:
            h.close_connection = True
            h.send_json({"ok": False, "error": "needs_confirm", "msg": why}, 403)
            return
        p = _read_json_body(h, length)
        if p is None:
            return
        if with_id:
            p["id"] = _q1(parse_qs(u.query), "id") or p.get("id")
        try:
            code, out = fn(aid, p)
        except ValueError as e:
            code, out = 400, {"ok": False, "msg": str(e)[:300]}
        h.send_json(out, code)
    return run


# ---------------- 交给 Agent（平台 handoff 钩子） ----------------
def handoff_hook(conv, objects):
    if not objects:
        raise ValueError("请先选择要交出去的随手记")
    rows, items = [], []
    for o in objects:
        if o["type"] != "note":
            raise ValueError("随手记只能交随手记")
        it = core.get_item(o["id"])
        if not it:
            raise ValueError("这篇不在了：%s" % (o.get("name") or o["id"]))
        items.append(it)
        rows.append({"type": "note", "id": it["id"], "name": it.get("title") or md.plain(it.get("body") or "", 30) or "无标题",
                     "summary": "%s · %s · %d 字%s" % (core.cat_name(it["cat"]), it.get("date") or "",
                                                     len(it.get("body") or ""),
                                                     (" · #" + " #".join(it["tags"][:5])) if it.get("tags") else "")})
    extra = "\n".join([
        "读全文：插件工具 notes.read {\"id\": \"<上面的 id>\"}（POST /api/agent/plugins/call {\"plugin\": \"notes\", \"action\": \"read\", \"params\": {…}}）；"
        "找别的：notes.list / notes.search {\"q\": \"…\"}。",
        "写回（存成新版本，原文保留，用户对比后采用；会收到通知）：notes.save_version {\"id\": \"…\", \"body\": \"新正文 Markdown\", "
        "\"title\": \"可选\", \"tags\": [\"可选\"], \"note\": \"改了什么\"}。内容超过 60KB 用 POST /api/agent/jot/version?id=<id>，请求体同样是这个 JSON。",
        "要另起一篇（比如周报、月度回顾）：notes.create {\"cat\": \"%s\", \"title\": \"…\", \"body\": \"…\"}，存为不公开的草稿。"
        % core.default_note_cat(),
        "现有分类（用户可以自己增删改，cat 填 id）：" + "、".join(
            "%s=%s" % (k, core.cat_name(k)) for k in core.note_cats()) + "；工作记录（work）由用户自己记。",
        "图片引用写成 ![说明](/api/jot/img?id=<图片 id>)，只能用这篇里已有的图片；不要动公开分享。",
        "正文里单独一行的 ::audio[标题](…)、::video[标题](…)、::embed[标题](链接) 是插入的音频/视频/外站嵌入"
        "（notes.read 的 media 字段有可读说明），写回时原样保留这些行（可以改方括号里的标题）。",
    ])

    def after(mid):
        for it in items:
            try:
                core.grant(it["id"], conv)
            except LookupError:
                pass
    return {"objects": rows, "extra": extra, "after": after}


def data_notes():
    """ctx.data("notes") / /api/agent/data?name=notes：随手记（不含工作记录，那份是 work_records）摘要，只读。"""
    return {"ok": True, "data": [_agent_row(it) for it in core.all_items() if it["kind"] == "note"]}


def _tick(state):
    try:
        r = core.cleanup()
        if r["img"] or r["wr"]:
            print("[notes] 清理：图片 %d 张、工作记录附加信息 %d 份" % (r["img"], r["wr"]), flush=True)
    except Exception as e:
        print("[notes] 清理出错：%r" % e, flush=True)


def search_notes(args, ctx):
    """全局搜索提供者（search.source.notes，2026-11-30）：标题、正文（去掉 Markdown 记号）、标签。
    工作记录（wr-…）不在这里出：内核的 work_records 类型已经搜了，跳转地址也是随手记的工作记录分类。"""
    from wbcore import search as S
    words, limit = args["words"], args["limit"]
    cmap = core.cat_map()
    hits, partial = [], False
    for d in core.all_notes():
        if S.expired(args):
            partial = True
            break
        title, body, tags = d.get("title") or "", d.get("body") or "", " ".join(d.get("tags") or [])
        if not S.match(words, title, body, tags):      # 先按原文粗筛，命中的再去掉 Markdown 记号
            continue
        text = md.plain(body, S.TEXT_SCAN_MAX)
        sub = "随手记 · " + core.cat_name(d.get("cat") or "", cmap) + (" · " + d["date"] if d.get("date") else "")
        hits.append({"id": d["id"], "title": title or md.plain(body, 40) or "无标题", "text": text, "hay": tags,
                     "sub": sub, "url": "/?mode=notes&id=" + d["id"], "time": int(d.get("updated") or d.get("created") or 0)})
    hits.sort(key=lambda h: -h["time"])
    return {"items": hits[:limit + 1], "more": len(hits) > limit, "partial": partial}


HOME_CARD_N = 4


def home_card():
    """首页小卡「随手记」：最近 4 篇（工作记录不算，它在「工作记录」分类里），每行「标题 / 分类 · 日期」，草稿标出来；
    底部「写一篇」直接打开新文章编辑器（/?mode=notes&view=new）。"""
    r = core.query("", "", "", "", 60, 0)
    rows = [x for x in r["items"] if x.get("cat") != core.WORK][:HOME_CARD_N]
    items = [{"title": x.get("title") or x.get("excerpt") or "（无标题）",
              "sub": " · ".join(v for v in (x.get("cat_name") or "", x.get("date") or "") if v),
              "url": "/?mode=notes&id=" + x["id"], "badge": "草稿" if x.get("draft") else ""} for x in rows]
    return {"type": "list", "items": items, "empty": "还没有文章，写下第一篇吧",
            "actions": [{"text": "写一篇", "url": "/?mode=notes&view=new"}]}


def register(r):
    # 首页小卡（2026-11-30，标准卡片数据，见 docs/PLUGIN_DEV.md §18）：最近几篇（不含工作记录）+「写一篇」
    r.home("card", key="recent", title="最近随手记", data=home_card, url="/?mode=notes", link="全部", icon="note", order=32, live=("note",))
    r.nav("notes", "/?mode=notes", "随手记", "随手记", order=32, icon="note")
    r.page("notes", lambda q: views.notes_html(q.get("nid", ""), q.get("cat", ""), q.get("view", "")), "随手记")
    for path in _STATIC:
        r.get(path, _static)
    r.get("/api/jot/list", api_list)
    r.get("/api/jot/get", api_get)
    r.get("/api/jot/diff", api_diff)
    r.get("/api/jot/img", api_img)
    r.get("/api/jot/status", api_status)
    r.stream_post("/api/jot/save", api_save)
    r.stream_post("/api/jot/render", api_render)
    r.stream_post("/api/jot/img/upload", api_img_upload)
    r.get("/api/jot/media", api_media)
    r.get("/api/jot/media/status", api_media_status)
    r.post("/api/jot/media/init", api_media_init)
    r.stream_post("/api/jot/media/chunk", api_media_chunk)
    r.post("/api/jot/embed", api_embed)
    r.post("/api/jot/delete", api_delete)
    r.post("/api/jot/share", api_share)
    r.post("/api/jot/song", api_song)
    r.post("/api/jot/cover", api_cover)
    r.post("/api/jot/version/adopt", api_adopt)
    r.post("/api/jot/version/delete", api_vdel)
    r.get("/api/jot/cats", api_cats)
    r.post("/api/jot/cats", api_cats_post)
    r.get("/api/jot/tags", api_tags)
    r.post("/api/jot/tags", api_tags_post)
    r.stream_post("/api/agent/jot/version", _agent_stream(_save_version, True))
    r.stream_post("/api/agent/jot/create", _agent_stream(_create, False))
    r.public_get("/n/", public.handle, prefix=True)
    r.api_key(wechat.APPID_KEY, wechat.APPID_ENV, "公众号 AppID（可选）", "公开页微信分享卡片（JS-SDK）",
              "公众号后台 → 设置与开发 → 基本配置；还要把公开页域名加进「JS 接口安全域名」", order=10)
    r.api_key(wechat.SECRET_KEY, wechat.SECRET_ENV, "公众号 AppSecret（可选）", "公开页微信分享卡片（JS-SDK）",
              "公众号后台 → 设置与开发 → 基本配置；服务器出口 IP 要在 IP 白名单里", refresh=(), order=11)
    S = lambda mx, desc="": {"type": "string", "max": mx, "desc": desc}   # noqa: E731
    I = lambda desc="": {"type": "integer", "desc": desc}   # noqa: E731
    tags = {"type": ["array", "string"], "max": 500, "desc": "标签数组（或空格/逗号分隔的文字），可省"}
    r.capability("notes.list", tool_list, label="随手记",
                 desc="列出随手记，按日期倒序；分类用户可以自己增删改名，返回的 cats 是当前分类 [id, 名称]",
                 schema={"cat": S(40, "分类 id（如 idea/insight/diary/article/work，或用户新建的 c-xxxxxxxx），可省"),
                         "q": S(500, "关键词，可省"), "tag": S(100, "标签，可省"), "month": S(7, "YYYY-MM，可省"),
                         "limit": I("默认 50，最多 200"), "offset": I("分页")})
    r.capability("notes.search", tool_search, label="随手记", desc="按关键词搜随手记（标题、正文、标签、工作记录各字段）",
                 schema={"q": dict(S(500, "关键词（空格分隔=都要有）"), required=True), "cat": S(40, "可省"), "limit": I("可省")})
    r.capability("notes.read", tool_read, label="随手记",
                 desc="读一篇全文（Markdown）和它的版本列表；media 是正文里插入的音视频/外站嵌入（类型、标题、来源）",
                 schema={"id": dict(S(80, "随手记 id（工作记录是 wr-…）"), required=True)})
    r.capability("notes.save_version", tool_save_version, mode="write", label="随手记", timeout=30,
                 undo=undo_save_version,
                 desc="写回成新版本（原文保留，用户对比后采用或删除；用户也能在首页撤销这个版本）",
                 schema={"id": dict(S(80, "原文 id"), required=True), "body": dict(S(200000, "新正文（Markdown）"), required=True),
                         "title": S(500, "新标题，可省"), "tags": dict(tags, desc="新标签数组，可省"), "note": S(500, "改了什么，可省")})
    r.capability("notes.create", tool_create, mode="write", label="随手记", timeout=30, undo=undo_create,
                 desc="新建一篇不公开的草稿（比如周报、月度回顾），用户会收到通知",
                 schema={"cat": S(40, "分类 id（工作记录 work 除外，见 notes.list 返回的 cats），默认 article（文章）"),
                         "title": S(500, "标题"), "body": S(200000, "正文（Markdown）"), "tags": tags,
                         "date": S(10, "YYYY-MM-DD，可省=今天")})
    r.handoff(handoff_hook)
    r.capability("data.notes", lambda a, c: {"ok": True, "data": data_notes()}, label="随手记", desc="随手记摘要（不含工作记录，那份是 data.work_records），只读")
    r.tick(_tick, order=62)
    from wbcore import search as _search   # 全局搜索（2026-11-30）：包停用就不参与
    r.capability("search.source.notes", search_notes, label="随手记", agent=False, meta={"order": 70},
                 schema=_search.SOURCE_SCHEMA, desc="全局搜索提供者：随手记（标题、正文、标签）")


from wbcore import chat as chat_mod  # noqa: E402
from wbcore import agent_confirm  # noqa: E402
from wbcore.agent import public_url  # noqa: E402
from wbcore.config import NOTIFY_SENDER  # noqa: E402
