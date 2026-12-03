"""跨设备剪贴板的接口、通知、能力和事件（存储在 clip.py）。由 pack.register 调 register(r)。

浏览器接口（登录；X-WB: 1；POST 再查同源）：
  GET  /api/files/clip?since=<rev>     列表；since 等于当前 rev 时 changed=false、不回列表
  POST /api/files/clip                 新建：Content-Type application/json {text} 或 image/png|jpeg|webp|gif 原始字节
                                       可选头 X-WB-Push: <本机推送地址>（通知时跳过发送设备自己）
  GET  /api/files/clip/img?id=&thumb=1&dl=1   图片（鉴权下载，复用快传的 serve：nosniff、CSP、Range）
  POST /api/files/clip/pin {id, pinned}
  POST /api/files/clip/delete {id}
  POST /api/files/clip/clear {}        清空未置顶
能力：clip.latest（read）、clip.push（write，只能发文字，rule_action；能撤销：Agent 直接发，用户在首页「Agent 最近做了什么」能撤）
事件：clip.added
"""
import json
import threading
import time
from urllib.parse import parse_qs, urlparse

from packs.files import clip, core
from wbcore import util as _util

NOTIFY_URL = "/?mode=files&view=clip"
PUSH_EP_MAX = 2048


def _q1(q, k):
    return (q.get(k) or [""])[0]


def _same_origin(h):
    return _util.same_origin(h.headers)


def _forbid(h, close=False):
    if close:
        h.close_connection = True
    h.send_json({"ok": False, "msg": "forbidden"}, 403)


def settings_info():
    return {"keep_days": clip.keep_days(), "notify": clip.notify_on(), "max_items": clip.MAX_ITEMS,
            "pin_max": clip.PIN_MAX, "text_max": clip.TEXT_MAX, "image_max": clip.IMAGE_MAX}


# ---------------- 新建之后：通知 + 事件（都不阻塞、出错不影响请求） ----------------
def _push_body(it):
    if it["kind"] == "image":
        return "[图片]"
    t = " ".join(it["text"].split())
    return t[:60] + ("…" if len(t) > 60 else "")


def _notify(it, exclude):
    if not clip.notify_on():
        return
    try:
        if not webpush.has_subs():
            return
    except Exception:
        return
    body = _push_body(it)
    if it.get("device"):
        body = "%s · %s" % (it["device"], body)

    def run():
        try:
            webpush.send("剪贴板", body, NOTIFY_URL, "wb-clip", "normal", None, exclude or None)
        except Exception as e:
            print("[files] 剪贴板通知没发出：%r" % (e,), flush=True)
    threading.Thread(target=run, daemon=True, name="clip-push").start()


def _emit(it):
    try:
        events.emit("pack:files", "clip.added",
                    {"id": it["id"], "kind": it["kind"], "text": (it.get("text") or "")[:500],
                     "device": it.get("device") or "", "created": int(it.get("created") or 0)},
                    dedupe_key=it["id"])
    except Exception as e:   # emit 本身不抛；再兜一层
        print("[files] clip.added 没发出：%r" % (e,), flush=True)


def after_add(it, exclude=None):
    _notify(it, exclude)
    _emit(it)


# ---------------- 浏览器接口 ----------------
def api_list(h, u, q):
    if h.headers.get("X-WB") != "1":
        _forbid(h)
        return
    since = _q1(q, "since")
    out = clip.listing(since if since else None)
    out.update(ok=True, settings=settings_info(), now=int(time.time()))
    h.send_json(out)


def api_create(h, u, length, aid):
    """stream_post：内核已查登录、X-WB 和 Origin；这里再查 Sec-Fetch-Site，按 Content-Type 分文字 / 图片。"""
    if not _same_origin(h):
        _forbid(h, close=True)
        return
    ctype = (h.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    device = clip.device_of(h.headers.get("User-Agent", ""))
    ep = (h.headers.get("X-WB-Push") or "").strip()
    ep = ep if 0 < len(ep) <= PUSH_EP_MAX and ep.startswith("https://") else ""
    if ctype == "application/json":
        if length <= 0 or length > clip.JSON_BODY_MAX:
            h.close_connection = True
            h.send_json({"ok": False, "msg": "文字太长：最多 %s" % core.human(clip.TEXT_MAX)} if length > 0
                        else {"ok": False, "msg": "内容是空的"}, 413 if length > 0 else 400)
            return
        try:
            raw = h.rfile.read(length)
            if len(raw) != length:
                raise IOError
        except Exception:
            h.close_connection = True
            h.send_json({"ok": False, "msg": "上传中断"}, 400)
            return
        try:
            p = json.loads(raw.decode("utf-8"))
        except Exception:
            h.send_json({"ok": False, "msg": "bad json"}, 400)
            return
        if not isinstance(p, dict) or "text" not in p:
            h.send_json({"ok": False, "msg": "要传 {text}"}, 400)
            return
        code, out = clip.add_text(p.get("text"), device)
        if code == 200:
            after_add(out["item"], ep)
        h.send_json(out, code)
        return
    if ctype.startswith("image/"):
        code, out, consumed = clip.add_image_stream(h.rfile, length, ctype, device)
        if not consumed:
            h.close_connection = True
        if code == 200:
            after_add(out["item"], ep)
        h.send_json(out, code)
        return
    h.close_connection = True
    h.send_json({"ok": False, "msg": "文字用 application/json，图片用 image/png|jpeg|webp|gif"}, 415)


def api_img(h, u, q):
    it = clip.get(_q1(q, "id"))
    if not it or it["kind"] != "image":
        h.send_json({"ok": False, "msg": "这张图不在了（可能已过期或被删除）"}, 404)
        return
    m = clip.serve_meta(it)
    if _q1(q, "thumb") == "1" and _q1(q, "dl") != "1":
        path, ctype = clip.thumb(it)
        m = dict(m, path=path, ext="jpg" if ctype == "image/jpeg" else m["ext"])
    core.serve(h, m, inline=_q1(q, "dl") != "1")


def _post_guard(h):
    if not _same_origin(h):
        _forbid(h)
        return False
    return True


def _need_id(p):
    cid = str((p or {}).get("id") or "")
    return cid if clip.ID_RE.fullmatch(cid) else ""


def api_pin(h, p):
    if not _post_guard(h):
        return
    cid = _need_id(p)
    if not cid:
        h.send_json({"ok": False, "msg": "id 不对"}, 400)
        return
    try:
        it = clip.set_pinned(cid, bool(p.get("pinned")))
    except LookupError as e:
        h.send_json({"ok": False, "msg": str(e)}, 404)
        return
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 409)
        return
    h.send_json({"ok": True, "item": it})


def api_delete(h, p):
    if not _post_guard(h):
        return
    cid = _need_id(p)
    if not cid:
        h.send_json({"ok": False, "msg": "id 不对"}, 400)
        return
    if not clip.delete(cid):
        h.send_json({"ok": False, "msg": "这条不在了"}, 404)
        return
    h.send_json({"ok": True})


def api_clear(h, p):
    if not _post_guard(h):
        return
    h.send_json({"ok": True, "deleted": clip.clear()})


# ---------------- 能力 ----------------
def cap_latest(args, ctx):
    try:
        limit = int(args.get("limit") or 5)
    except (TypeError, ValueError):
        raise ValueError("limit 要是 1–20 的整数")
    limit = max(1, min(20, limit))
    rows = clip.listing()["items"][:limit]
    out = []
    for it in rows:
        r = {k: it[k] for k in ("id", "kind", "device", "created", "pinned")}
        if it["kind"] == "text":
            r["text"] = it["text"]
        else:
            r["image"] = {"mime": it["mime"], "size": it["size"], "w": it["w"], "h": it["h"]}
        out.append(r)
    return {"ok": True, "items": out}


def _caller_device(ctx):
    if ctx.agent:
        try:
            return ("Agent · " + chat_mod.agent_name(ctx.agent))[:40]
        except Exception:
            return "Agent"
    c = str(ctx.caller or "")
    if c.startswith("rule:"):
        return "联动规则"
    if c.startswith(("pack:", "plugin:")):
        try:
            return ("插件 · " + _caps.provider_name(c[5:] if c.startswith("pack:") else c))[:40]
        except Exception:
            return "插件"
    return "工作台"


def cap_push(args, ctx):
    code, out = clip.add_text(args.get("text"), _caller_device(ctx), by=str(ctx.caller or "")[:80])
    if code != 200:
        return code, out
    after_add(out["item"])
    n = len(args.get("text") or "")
    # Agent / 联动的操作记录（2026-12-02）：不记文字内容，只记字数；撤销 = 从剪贴板删掉这一条
    ctx.journal("clip", out["item"]["id"], name="一段文字（%d 字）" % n, summary="往剪贴板发了一段文字（%d 字）" % n,
                undo={"id": out["item"]["id"]}, url="/?mode=files&view=clip")
    return 200, {"ok": True, "item": {k: out["item"][k] for k in ("id", "kind", "device", "created")}}


def undo_push(entry, ctx):
    """撤销 clip.push：从剪贴板删掉那一条（和剪贴板别的写操作同一个事务锁）。已推到手机的通知收不回。
    之后被置顶了 409，已过期 / 被删 410。"""
    cid = entry["undo"]["id"]
    with clip._Tx() as d:
        it = next((x for x in d["items"] if x.get("id") == cid), None)
        if it is None or it.get("pinned"):
            d["_nochange"] = True
        else:
            d["items"] = [x for x in d["items"] if x.get("id") != cid]
            clip._remove_files(it)
    if it is None:
        raise LookupError("这一条已经不在剪贴板里了（可能已过期或被删掉）")
    if it.get("pinned"):
        raise ValueError("这一条你之后置顶了，没有删；不要的话去剪贴板里自己删")
    return {"ok": True, "msg": "已从剪贴板删掉这一条（已经推到手机的通知收不回）"}


def register(r):
    r.get("/api/files/clip", api_list)
    r.stream_post("/api/files/clip", api_create)
    r.get("/api/files/clip/img", api_img)
    r.post("/api/files/clip/pin", api_pin)
    r.post("/api/files/clip/delete", api_delete)
    r.post("/api/files/clip/clear", api_clear)
    r.setting("files_clip_keep_days", "剪贴板保留天数", default=core.DEFAULTS["files_clip_keep_days"], type="number",
              help="0–365；0 = 不过期（置顶的不过期）", order=40)
    r.setting("files_clip_notify", "剪贴板通知", default=core.DEFAULTS["files_clip_notify"], type="number",
              help="1 = 新内容推送到已开启通知的设备，0 = 不推送", order=50)
    r.capability("clip.latest", cap_latest, label="剪贴板",
                 desc="读跨设备剪贴板最近几条（新的在前；文字给全文，图片只给类型和大小）",
                 schema={"limit": {"type": ["integer", "string"], "desc": "几条，默认 5，最多 20"}})
    r.capability("clip.push", cap_push, mode="write", label="剪贴板", timeout=10, undo=undo_push,
                 meta={"rule_action": True},
                 desc="把一段文字发到用户的跨设备剪贴板（手机/电脑收到通知，点一下就能复制）；用户让你发时才用",
                 schema={"text": {"type": "string", "required": True, "max": clip.TEXT_MAX, "desc": "文字，最多 64KB"}})
    r.event("clip.added", label="剪贴板", desc="剪贴板新来一条（文字或图片，任何设备 / Agent / 联动发的）",
            schema={"id": {"type": "string", "max": 32, "desc": "条目 id"},
                    "kind": {"type": "string", "enum": ["text", "image"], "desc": "text 文字 / image 图片"},
                    "text": {"type": "string", "max": 500, "desc": "文字前 500 字（图片为空）"},
                    "device": {"type": "string", "max": 40, "desc": "来源设备：iPhone / Android / Windows / Mac / Agent · 名字…"},
                    "created": {"type": "integer", "desc": "时间（秒）"}},
            sample={"id": "0123456789abcdef0123456789abcdef", "kind": "text", "text": "样品 A 今日报价 7820",
                    "device": "iPhone", "created": 1764400000})


from wbcore import chat as chat_mod  # noqa: E402
from wbcore import webpush  # noqa: E402
from wbcore.plugins import capabilities as _caps  # noqa: E402
from wbcore.plugins import events  # noqa: E402
