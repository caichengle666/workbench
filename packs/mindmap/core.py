"""思维导图一方插件的 HTTP 适配；存储仍委托给受限内核数据服务。"""
import json
import os
import re
from urllib.parse import parse_qs, urlparse

from packs.mindmap import agent, gen, tasks, views
from wbcore import mindmap as store
from wbcore import chat as chat_service
from wbcore import util as _util
from wbcore.util import when_text


_ASSETS = {
    "/static/mindmap.js": ("text/javascript; charset=utf-8", "mindmap.js"),
    "/static/mindmap.css": ("text/css; charset=utf-8", "mindmap.css"),
}


def _serve_asset(handler, path):
    entry = _ASSETS.get(path)
    if not entry:
        handler.send_json({"ok": False, "msg": "not found"}, 404)
        return
    content_type, filename = entry
    handler.send_pack_file(os.path.join(os.path.dirname(__file__), "static", filename), content_type, max_bytes=512 * 1024)


def _qid(query):
    """查询参数 ?id=<导图 id>；没带返回 main（和以前一样），不合法抛 ValueError。"""
    raw = (query.get("id") or [None])[0]
    if raw is None or raw == "":
        return store.MAIN_ID
    return store.valid_map_id(raw)


def _query_of(handler):
    return parse_qs(urlparse(handler.path).query)


def _same_origin(handler):
    return _util.same_origin(handler.headers)


def _send_error(handler, exc, fallback):
    """统一的错误回复：冲突 409（带服务器版本）、不存在 404、参数/上限 400、其他 500（不把异常细节给前端）。"""
    if isinstance(exc, store.MindMapConflict):
        handler.send_json({"ok": False, "msg": str(exc), "map": exc.current}, 409)
    elif isinstance(exc, LookupError):
        handler.send_json({"ok": False, "msg": str(exc) or "没有找到"}, 404)
    elif isinstance(exc, ValueError):
        handler.send_json({"ok": False, "msg": str(exc)}, 400)
    else:
        print("[mindmap] %s：%r" % (fallback, exc), flush=True)
        handler.send_json({"ok": False, "msg": fallback}, 500)


def _get_map(handler, _url, query):
    try:
        mid = _qid(query)
        handler.send_json({"ok": True, "id": mid, "map": store.mindmap_load(mid)})
    except Exception as exc:
        _send_error(handler, exc, "思维导图读取失败")


def _get_list(handler, _url, _query):
    try:
        maps = store.mindmap_list()
        trash = store.mindmap_trash_list()
        handler.send_json({"ok": True, "maps": maps, "limit": store.MINDMAP_MAX_MAPS, "trash_count": len(trash)})
    except Exception as exc:
        _send_error(handler, exc, "导图列表读取失败")


def _get_trash(handler, _url, _query):
    try:
        handler.send_json({"ok": True, "items": store.mindmap_trash_list(), "limit": store.MINDMAP_MAX_TRASH})
    except Exception as exc:
        _send_error(handler, exc, "最近删除读取失败")


def _get_undo(handler, _url, query):
    try:
        mid = _qid(query)
        handler.send_json({"ok": True, "map_id": mid, **agent.undo_status(mid)})
    except Exception as exc:
        _send_error(handler, exc, "撤销状态读取失败")


def _get_result(handler, _url, query):
    aid = (query.get("agent") or [""])[0]
    request_id = (query.get("request_id") or [""])[0]
    if aid not in [row[0] for row in chat_service.CHAT_AGENTS] or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        handler.send_json({"ok": False, "msg": "建议编号或 Agent 无效"}, 400)
        return
    try:
        want = _qid(query) if (query.get("id") or [""])[0] else None
    except ValueError as exc:
        handler.send_json({"ok": False, "msg": str(exc)}, 400)
        return
    if tasks.is_cancelled(request_id):
        handler.send_json({"ok": True, "status": "cancelled", "request_id": request_id, "agent": aid})
        return
    try:
        out = agent.parse_proposal(aid, request_id)
        if want is not None and out.get("map_id") and out["map_id"] != want:
            handler.send_json({"ok": False, "msg": "这份建议属于另一张导图，请切换到那张导图再查看",
                               "map_id": out["map_id"]}, 409)
            return
        handler.send_json({"ok": True, **out})
    except LookupError as exc:
        handler.send_json({"ok": False, "msg": str(exc)}, 404)
    except Exception:
        handler.send_json({"ok": False, "msg": "导图建议读取失败"}, 500)


def _get_tasks(handler, _url, query):
    try:
        mid = _qid(query)
        handler.send_json({"ok": True, "map_id": mid, "tasks": tasks.list_tasks(agent, mid)})
    except ValueError as exc:
        handler.send_json({"ok": False, "msg": str(exc)}, 400)
    except Exception:
        handler.send_json({"ok": False, "msg": "导图任务读取失败"}, 500)


def _get_gen_tasks(handler, _url, _query):
    try:
        handler.send_json({"ok": True, "tasks": tasks.list_gen_tasks(agent), "timeout_sec": gen.TIMEOUT_SEC,
                           "max_chars": gen.MAX_SOURCE_CHARS})
    except Exception as exc:
        _send_error(handler, exc, "生成任务读取失败")


def _get_gen_result(handler, _url, query):
    aid = (query.get("agent") or [""])[0]
    rid = (query.get("request_id") or [""])[0]
    if aid not in [row[0] for row in chat_service.CHAT_AGENTS] or not re.fullmatch(r"[0-9a-f]{32}", rid):
        handler.send_json({"ok": False, "msg": "任务编号或 Agent 无效"}, 400)
        return
    try:
        out = gen.result(aid, rid)
        if out.get("status") in ("invalid", "timeout", "pending"):
            req, _reply, _rev = agent._request_and_reply(aid, rid)
            out["retry"] = gen.request_info(req)       # 重试时回填原文和标题（用户自己的文字）
        handler.send_json({"ok": True, **out})
    except Exception as exc:
        _send_error(handler, exc, "生成结果读取失败")


_GET = {
    "/api/mindmap": _get_map,
    "/api/mindmap/list": _get_list,
    "/api/mindmap/trash": _get_trash,
    "/api/mindmap/agent/undo": _get_undo,
    "/api/mindmap/agent/result": _get_result,
    "/api/mindmap/agent/tasks": _get_tasks,
    "/api/mindmap/gen/tasks": _get_gen_tasks,
    "/api/mindmap/gen/result": _get_gen_result,
}


def get_route(handler, url, query):
    if url.path in _ASSETS:
        _serve_asset(handler, url.path)
    elif url.path in _GET:
        _GET[url.path](handler, url, query)
    else:
        handler.send_json({"ok": False, "msg": "not found"}, 404)


def _strict(payload, required, optional=()):
    if not isinstance(payload, dict) or not set(required) <= set(payload) or not set(payload) <= set(required) | set(optional):
        raise ValueError("请求格式不正确")
    return payload


def _post_save(handler, payload, mid):
    saved = store.mindmap_save(payload, mid)
    handler.send_json({"ok": True, "id": mid, "map": saved})


def _with_map(selection, mid):
    """preview / send 的 selection：?id= 和 selection.map_id 都可以给，给了两个就必须一致。"""
    if not isinstance(selection, dict):
        return selection
    if "map_id" in selection and selection["map_id"] != mid:
        raise ValueError("导图编号前后不一致，请刷新页面后重试")
    if mid != store.MAIN_ID:
        selection = dict(selection, map_id=mid)
    return selection


def _post_preview(handler, payload, mid):
    handler.send_json({"ok": True, **agent.build_preview(_with_map(payload, mid))})


def _post_send(handler, payload, mid):
    if isinstance(payload, dict) and "selection" in payload:
        payload = dict(payload, selection=_with_map(payload["selection"], mid))
    out = agent.send_requests(payload)
    try:
        tasks.record(out)   # 登记成后台任务：关掉页面再回来还能接着审核
    except Exception as exc:
        print("[mindmap] 任务登记失败：%r" % exc, flush=True)
    handler.send_json({"ok": True, **out})


def _post_apply(handler, payload, mid):
    if not isinstance(payload, dict) or set(payload) != {"agent", "request_id", "indexes"}:
        handler.send_json({"ok": False, "msg": "应用请求格式不正确"}, 400)
        return
    aid, request_id = payload.get("agent"), payload.get("request_id")
    if aid not in [row[0] for row in chat_service.CHAT_AGENTS] or not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        handler.send_json({"ok": False, "msg": "建议编号或 Agent 无效"}, 400)
        return
    if tasks.is_cancelled(request_id):
        handler.send_json({"ok": False, "msg": "这个导图任务已取消"}, 409)
        return
    try:
        owner = agent.parse_proposal(aid, request_id).get("map_id")
    except LookupError as exc:
        handler.send_json({"ok": False, "msg": str(exc)}, 404)
        return
    if owner and owner != mid:
        handler.send_json({"ok": False, "msg": "这份建议属于另一张导图，请切换到那张导图再应用", "map_id": owner}, 409)
        return
    out = agent.apply_selected(aid, request_id, payload.get("indexes"))
    try:
        tasks.mark_applied(request_id, aid, out.get("applied"))
    except Exception:
        pass
    handler.send_json({"ok": True, **out})


def _post_task(handler, payload, mid):
    if not isinstance(payload, dict) or set(payload) != {"request_id", "op"}:
        handler.send_json({"ok": False, "msg": "任务请求格式不正确"}, 400)
        return
    explicit = (_query_of(handler).get("id") or [""])[0]
    handler.send_json({"ok": True, **tasks.update(payload["request_id"], payload["op"], mid if explicit else None)})


def _post_undo(handler, payload, mid):
    if payload != {}:
        handler.send_json({"ok": False, "msg": "撤销请求格式不正确"}, 400)
        return
    handler.send_json({"ok": True, **agent.undo_last(mid)})


def _post_create(handler, payload, _mid):
    _strict(payload, (), ("title", "copy_from"))
    title = payload.get("title")
    if title is not None and not isinstance(title, str):
        raise ValueError("导图名称格式不正确")
    src = payload.get("copy_from")
    if src is not None:
        src = store.valid_map_id(src)
    new_id, m = store.mindmap_create(title, copy_from=src)
    handler.send_json({"ok": True, "id": new_id, "map": m, "summary": _summary(new_id, m)})


def _post_rename(handler, payload, _mid):
    _strict(payload, ("id", "title"), ("revision",))
    mid = store.valid_map_id(payload["id"])
    m = store.mindmap_rename(mid, payload["title"], payload.get("revision"))
    handler.send_json({"ok": True, "id": mid, "map": m})


def _post_delete(handler, payload, _mid):
    _strict(payload, ("id",))
    mid = store.valid_map_id(payload["id"])
    out = store.mindmap_delete(mid)
    # 删除后清掉它的撤销记录、取消它还在等的 Agent 任务：以后同一个 id（main）再出现时不会串到新导图上
    try:
        agent.clear_undo(mid)
    except Exception as exc:
        print("[mindmap] 清撤销记录失败：%r" % exc, flush=True)
    try:
        out["cancelled_tasks"] = tasks.cancel_for_map(mid)
    except Exception as exc:
        print("[mindmap] 取消导图任务失败：%r" % exc, flush=True)
    handler.send_json({"ok": True, **out})


def _post_restore(handler, payload, _mid):
    _strict(payload, ("trash_id",))
    new_id, m = store.mindmap_restore(payload["trash_id"])
    handler.send_json({"ok": True, "id": new_id, "map": m, "summary": _summary(new_id, m)})


def _post_purge(handler, payload, _mid):
    _strict(payload, ("trash_id",))
    mid = store.mindmap_purge(payload["trash_id"])
    handler.send_json({"ok": True, "id": mid})


def _post_gen_preview(handler, payload, _mid):
    handler.send_json({"ok": True, **gen.build_preview(payload)})


def _post_gen_send(handler, payload, _mid):
    out = gen.send(payload)
    try:
        tasks.record(out)
    except Exception as exc:
        print("[mindmap] 生成任务登记失败：%r" % exc, flush=True)
    handler.send_json({"ok": True, **out})


def _post_gen_create(handler, payload, _mid):
    out = gen.create_from_result(payload)
    handler.send_json({"ok": True, "id": out["id"], "map": out["map"], "existed": out["existed"],
                       "summary": _summary(out["id"], out["map"])})


def _post_gen_local(handler, payload, _mid):
    _strict(payload, ("text",), ("title",))
    handler.send_json({"ok": True, **gen.local_draft(payload["text"], payload.get("title") or "")})


def _post_gen_local_create(handler, payload, _mid):
    out = gen.local_create(payload)
    handler.send_json({"ok": True, "id": out["id"], "map": out["map"], "source": "local",
                       "summary": _summary(out["id"], out["map"])})


def _post_gen_task(handler, payload, _mid):
    if not isinstance(payload, dict) or set(payload) != {"request_id", "op"}:
        raise ValueError("任务请求格式不正确")
    t = tasks.get(payload["request_id"])
    if not t or t.get("kind") != "gen":
        raise LookupError("没有这个「从文字生成」任务")
    handler.send_json({"ok": True, **tasks.update(payload["request_id"], payload["op"], None)})


_POST = {
    "/api/mindmap/save": (_post_save, "思维导图保存失败"),
    "/api/mindmap/create": (_post_create, "新建导图失败"),
    "/api/mindmap/rename": (_post_rename, "导图改名失败"),
    "/api/mindmap/delete": (_post_delete, "删除导图失败"),
    "/api/mindmap/restore": (_post_restore, "恢复导图失败"),
    "/api/mindmap/purge": (_post_purge, "彻底删除失败"),
    "/api/mindmap/agent/preview": (_post_preview, "上下文预览失败"),
    "/api/mindmap/agent/send": (_post_send, "建议请求发送失败"),
    "/api/mindmap/agent/apply": (_post_apply, "导图建议应用失败"),
    "/api/mindmap/agent/task": (_post_task, "导图任务更新失败"),
    "/api/mindmap/agent/undo": (_post_undo, "思维导图撤销失败"),
    # 从文字生成（2026-11-30）
    "/api/mindmap/gen/preview": (_post_gen_preview, "生成预览失败"),
    "/api/mindmap/gen/send": (_post_gen_send, "生成请求发送失败"),
    "/api/mindmap/gen/create": (_post_gen_create, "从结果新建导图失败"),
    "/api/mindmap/gen/local": (_post_gen_local, "本地初稿生成失败"),
    "/api/mindmap/gen/local/create": (_post_gen_local_create, "从本地初稿新建导图失败"),
    "/api/mindmap/gen/task": (_post_gen_task, "生成任务更新失败"),
}


def post_route(handler, payload):
    """所有写接口：内核已查登录和 X-WB: 1，这里再查同源；?id=<导图 id> 可选，不带等于 main。"""
    path = urlparse(handler.path).path
    entry = _POST.get(path)
    if not entry:
        handler.send_json({"ok": False, "msg": "not found"}, 404)
        return
    if not _same_origin(handler):
        handler.send_json({"ok": False, "msg": "forbidden"}, 403)
        return
    fn, fallback = entry
    try:
        mid = _qid(_query_of(handler))
        fn(handler, payload, mid)
    except Exception as exc:
        _send_error(handler, exc, fallback)


def register(registrar):
    """由受信任 packs 注册器调用；所有入口随本包统一启停。"""
    registrar.nav("mindmap", "/?mode=mindmap", "思维导图", "思维", order=30, icon="plug")
    registrar.page("mindmap", lambda _query: views.mindmap_html(), "思维导图", shortcut=True)
    for path in (*_ASSETS.keys(), *_GET.keys()):
        registrar.get(path, get_route)
    for path in _POST:
        registrar.post(path, post_route)
    registrar.tick(_tick)
    # 首页小卡（2026-11-30，标准卡片数据，见 docs/PLUGIN_DEV.md §18）：最近的几张导图，点一下打开那张
    registrar.home("card", key="recent", title="最近导图", data=home_card, url="/?mode=mindmap", link="全部",
                   icon="plug", order=30, live=("mindmap",))
    # 能力（2026-11-30 起多张导图）：list 返回真实列表，read 按 id 读；create 是写能力（能撤销：移到「最近删除」）。
    registrar.capability("mindmap.list", _cap_list, label="思维导图",
                         desc="列出全部思维导图（id、标题、节点数、连线数、版本号、更新时间），新的在前")
    registrar.capability("mindmap.read", _cap_read, label="思维导图",
                         desc="读一张思维导图的全部节点和连线（id 用 mindmap.list 返回的，省略 = main）",
                         schema={"id": {"type": "string", "max": 40, "desc": "导图 id，省略 = main"}})
    registrar.capability("mindmap.create", _cap_create, mode="write", label="思维导图", undo=_undo_create,
                         meta={"rule_action": True},
                         desc="新建一张思维导图：给 title + 几条 nodes（标题做中心节点，节点围成一圈），"
                              "或给 tree 层级树（中心主题 + 多层子节点，自动左右展开排版；适合把一段文字 / 会议纪要整理成导图）；"
                              "不会改动已有导图。能撤销，直接建；建之前先跟用户确认要建什么",
                         schema={"title": {"type": "string", "max": store.MINDMAP_MAX_TITLE,
                                           "desc": "导图名称（给 nodes 时必填，也是中心节点文字；给 tree 时可省，默认取 tree.text）"},
                                 "tree": {"type": "object",
                                          "desc": "可选：层级树 {\"text\": 中心主题, \"note\": 备注(可省), \"children\": [同样的节点…]}；"
                                                  "最多 %d 个节点、%d 层，每个 text ≤%d 字；超出的部分裁掉并在 dropped 里说明；不能和 nodes 同时给" %
                                                  (gen.MAX_NODES, gen.MAX_DEPTH, store.MINDMAP_MAX_TEXT)},
                                 "nodes": {"type": ["array", "string"], "items": "string", "max": 12000,   # 数组项数 / 文字字数共用一个 max，条数由 handler 限 60
                                           "desc": "可选：子节点文字列表（最多 %d 条，每条 ≤%d 字）；也可以是一段文字，每行一个" %
                                                   (CREATE_MAX_NODES, store.MINDMAP_MAX_TEXT)}})


MAP_ID = store.MAIN_ID   # 兼容旧引用：不带 id 时的导图
HOME_CARD_N = 5


def home_card():
    """首页小卡「最近导图」：按更新时间新的在前取 5 张，每行「标题 / N 个节点 · 时间」，点了打开那张（?map=<id>）。"""
    rows = [r for r in store.mindmap_list(include_virtual_main=False) if not r.get("broken")]
    items = [{"title": r["title"] or "未命名导图", "sub": "%d 个节点 · %s" % (r["nodes"], when_text(r["updated"]) or "—"),
              "url": "/?mode=mindmap&map=" + r["id"]} for r in rows[:HOME_CARD_N]]
    return {"type": "list", "items": items, "empty": "还没有导图，点「全部」新建一张",
            "note": ("共 %d 张" % len(rows)) if len(rows) > HOME_CARD_N else ""}
CREATE_MAX_NODES = 60


def _summary(mid, m):
    return {"id": mid, "title": m["title"], "revision": m["revision"], "nodes": len(m["nodes"]), "edges": len(m["edges"])}


def _cap_list(args, ctx):
    rows = []
    for r in store.mindmap_list(include_virtual_main=False):
        if r.get("broken"):
            continue
        if r["id"] == store.MAIN_ID and not (r["nodes"] or r["revision"]):
            continue      # 和以前一样：main 还是空白就不列
        rows.append({k: r[k] for k in ("id", "title", "revision", "nodes", "edges", "updated")})
    return {"ok": True, "maps": rows, "limit": store.MINDMAP_MAX_MAPS}


def _cap_read(args, ctx):
    mid = (args.get("id") or MAP_ID).strip()
    try:
        store.valid_map_id(mid)
        m = store.mindmap_load(mid)
    except (ValueError, store.MindMapNotFound):
        return 404, {"ok": False, "error": "not_found", "msg": "没有导图「%s」（用 mindmap.list 看有哪些）" % mid[:40]}
    out = _summary(mid, m)
    out.update(ok=True, nodes=[{"id": n["id"], "text": n["text"], "color": n["color"]} for n in m["nodes"]],
               edges=m["edges"], node_count=len(m["nodes"]))
    return out


def _create_content(title, texts):
    """标题做中心节点（600, 400），其余节点围一圈；节点多时半径放大，保证互不重叠。"""
    import math
    import uuid
    root = {"id": uuid.uuid4().hex, "text": title, "x": 600.0, "y": 400.0, "color": "teal"}
    nodes, edges = [root], []
    n = len(texts)
    if n:
        radius = max(300.0, n * 240.0 / (2 * math.pi))   # 弧上相邻节点至少隔 240（节点宽 220）
        colors = ("blue", "amber", "rose", "violet", "teal")
        cx = max(600.0, radius + 130.0)
        cy = max(400.0, radius + 60.0)
        root["x"], root["y"] = round(cx, 2), round(cy, 2)
        for i, text in enumerate(texts):
            angle = -math.pi / 2 + 2 * math.pi * i / n
            node = {"id": uuid.uuid4().hex, "text": text, "x": round(cx + math.cos(angle) * radius, 2),
                    "y": round(cy + math.sin(angle) * radius, 2), "color": colors[i % len(colors)]}
            nodes.append(node)
            edges.append({"from": root["id"], "to": node["id"]})
    return {"nodes": nodes, "edges": edges}


def _cap_create(args, ctx):
    if args.get("tree") is not None:
        if args.get("nodes") is not None:
            raise ValueError("nodes 和 tree 只能给一个")
        items, why = gen.normalize_tree(args["tree"])
        title = args.get("title")
        if isinstance(title, str) and title.strip():
            title = store._valid_text(title, "导图名称", store.MINDMAP_MAX_TITLE)
        try:
            mid, m = gen.create_map(items, title)
        except store.MindMapLimit as exc:
            return 409, {"ok": False, "error": "limit", "msg": str(exc)}
        out = _summary(mid, m)
        _journal_create(ctx, mid, m)
        dropped = {"count": why.nodes, "reasons": why.summary()}
        out.update(ok=True, url="/?mode=mindmap&map=" + mid, dropped=dropped,
                   msg="已新建导图「%s」（%d 个节点）%s，在思维导图页切换到它即可查看" % (
                       m["title"], len(m["nodes"]), ("，另有 %d 个节点超出限制被裁掉" % dropped["count"]) if dropped["count"] else ""))
        return out
    if args.get("title") is None:
        raise ValueError("title 必填（或者给 tree）")
    title = store._valid_text(args.get("title"), "导图名称", store.MINDMAP_MAX_TITLE)
    raw = args.get("nodes")
    if raw is None:
        raw = []
    elif isinstance(raw, str):
        raw = raw.splitlines()
    texts = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("nodes 里每一项都要是文字")
        item = item.strip()
        if item:
            texts.append(store._valid_text(item, "节点内容", store.MINDMAP_MAX_TEXT))
    if len(texts) > CREATE_MAX_NODES:
        raise ValueError("节点最多 %d 条" % CREATE_MAX_NODES)
    try:
        mid, m = store.mindmap_create(title, content=_create_content(title, texts))
    except store.MindMapLimit as exc:
        return 409, {"ok": False, "error": "limit", "msg": str(exc)}
    out = _summary(mid, m)
    _journal_create(ctx, mid, m)
    out.update(ok=True, url="/?mode=mindmap&map=" + mid,
               msg="已新建导图「%s」（%d 个节点），在思维导图页切换到它即可查看" % (m["title"], len(m["nodes"])))
    return out


def _journal_create(ctx, mid, m):
    """Agent 操作记录（2026-12-02）：撤销 = 移到「最近删除」（还能恢复），只在建好以后没人改过（revision 没变）时。"""
    if ctx is not None and hasattr(ctx, "journal"):
        ctx.journal("mindmap", mid, name=m["title"], summary="新建思维导图「%s」（%d 个节点）" % (m["title"][:40], len(m["nodes"])),
                    undo={"id": mid, "revision": m["revision"]}, url="/?mode=mindmap&map=" + mid)


def _undo_create(entry, ctx):
    """撤销 mindmap.create：移到「最近删除」（和别的导图写操作同一把文件锁，在锁里核对 revision）。"""
    u = entry["undo"]
    try:
        out = store.mindmap_delete(store.valid_map_id(u["id"]), expect_revision=u["revision"])
    except store.MindMapNotFound:
        raise LookupError("这张导图已经不在了（可能你已经删了）")
    except store.MindMapConflict:
        raise ValueError("这张导图你之后又改过，没有移走；不要的话去思维导图里自己删")
    except store.MindMapLimit as exc:
        raise ValueError(str(exc))
    return {"ok": True, "msg": "导图「%s」已移到「最近删除」，需要的话还能恢复" % out["title"][:40], "trash_id": out["trash_id"]}


def _say(text):
    from wbcore.config import NOTIFY_SENDER, notify_agent
    chat_service.chat_append(notify_agent(), NOTIFY_SENDER, text)


def _tick(_state):
    try:
        tasks.tick(agent, _say)
    except Exception as exc:
        print("[mindmap] 后台任务检查出错：%r" % exc, flush=True)
