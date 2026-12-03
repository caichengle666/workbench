"""客户拜访：最小示例插件（一个 read 能力、一个 write 能力、一个事件、一个日程来源）。

只用标准库；数据只经 ctx.store 存取；不在模块顶层做事。
handle(ctx, name, args)：name 是能力全名（manifest provides 里的 name，日程来源是 calendar.source.<插件 id>），
args 已经由内核按 schema 校验过。
"""
import re
import time
import uuid

DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _items(ctx):
    items = ctx.store.get("items", [])
    return items if isinstance(items, list) else []


def _list(ctx, args):
    q = (args.get("customer") or "").strip()
    rows = [x for x in _items(ctx) if not q or q in x.get("customer", "")]
    limit = args.get("limit") or 50
    return {"ok": True, "msg": "共 %d 条" % len(rows), "items": list(reversed(rows))[:limit]}


def _add(ctx, args):
    nd = (args.get("next_date") or "").strip()
    if nd and not DATE_RE.match(nd):
        return {"ok": False, "msg": "下次跟进日期要写成 YYYY-MM-DD"}
    item = {"id": "v-" + uuid.uuid4().hex[:10], "customer": args["customer"].strip(), "note": (args.get("note") or "").strip(),
            "date": time.strftime("%Y-%m-%d"), "next_date": nd}
    items = _items(ctx)
    items.append(item)
    ctx.store.set("items", items[-500:])
    ctx.emit("visit_log.added", {"id": item["id"], "customer": item["customer"], "note": item["note"],
                                 "next_date": item["next_date"]}, dedupe_key=item["id"])
    return {"ok": True, "msg": "已记下", "item": item}


def _calendar(ctx, args):
    start, end = args["from"], args["to"]
    return [{"id": x["id"], "date": x["next_date"], "title": "跟进 " + x["customer"], "desc": x.get("note", "")[:300],
             "notify": True}
            for x in _items(ctx) if x.get("next_date") and start <= x["next_date"] <= end]


def handle(ctx, name, args):
    if name == "visit_log.list":
        return _list(ctx, args)
    if name == "visit_log.add":
        return _add(ctx, args)
    if name == "calendar.source.visit_log":
        return _calendar(ctx, args)
    return {"ok": False, "msg": "不认识的能力 %s" % name}
