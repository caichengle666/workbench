"""全局搜索（2026-11-30）：一个搜索框同时查导图节点、待办、日程、工作记录、聊天、文件、随手记……

需求：「一个搜索框同时查导图节点、待办、工作记录、聊天和文件，快捷键 Ctrl+K 唤出」。

**搜索提供者 = 能力注册表里名为 `search.source.<类型>` 的 read 能力**（和日程来源 `calendar.source.<id>` 同一个套路）：
  - 内核在这里登记：mindmap（导图标题 / 节点文字，思维导图包停用时不参与）、todos（日历待办）、calendar（其他日程来源：
    倒数日、各包的日程；待办和工作记录有自己的类型，不重复）、work_records（工作记录）、chat（聊天消息和附件文件名）。
  - 第一方包在 register(r) 里登记：`r.capability("search.source.files", fn, label="文件", agent=False,
    meta={"order": 60}, schema=search.SOURCE_SCHEMA)`（文件快传、随手记就是这样接的）。包停用 = 不参与。
  - 用户插件（plugins/）：provides 里名为 `<插件 id>.search` 的 read 能力（schema 至少收 q），就当它的搜索提供者，
    类型 id = 插件 id，名字 = 插件名；在子进程里跑，经 capabilities.call 调用（审计照记），插件停用就不参与。

handler(args, ctx)：args = {"q": 原始搜索词, "words": [小写化的关键词…], "limit": 每类上限, "until": 截止时间（time.time() 秒）}；
返回 {"items": [条目…], "more": 还有更多?, "partial": 因为超时没查完?}（也可以直接返回条目列表）。条目：
    {id, title, text?（摘要片段从这里截）, hay?（只参与匹配、不显示的文字，如标签、文件名）, sub?（副标题：在哪张导图、哪个会话）,
     url（同源相对地址，点了跳过去）, time?（unix 秒）, date?（YYYY-MM-DD，有日期的东西）}
内核对每条再核一遍「全部关键词都在 title/text/sub/hay 里」（大小写不敏感的子串，不分词），截摘要片段并标出命中位置，
清理控制字符、只认同源相对 url。提供方之间并行跑，总共 BUDGET 秒；到点还没回来的那一类标 partial（整体 partial=true），
已有结果照常返回。超时的线程不会被杀，所以 handler 要自己看 `until`（helpers：expired(args)）。

聊天记录可能很大：一次只读一个会话文件，按「文件 mtime/大小/inode」缓存每个会话的消息（总字数有上限，LRU），
新会话优先、会话里新消息优先，够数或到点就停。
"""
import bisect
import json
import os
import re
import threading
import time
from collections import OrderedDict
from datetime import timedelta

from wbcore.plugins import capabilities as caps

PREFIX = "search.source."
BUDGET = 1.5                 # 一次搜索总时间预算（秒）
DEFAULT_LIMIT = 8            # 每类默认条数
MAX_LIMIT = 50
Q_MAX = 200                  # 搜索词最多字数
MAX_WORDS = 8
WORD_MAX = 64
SNIPPET_BEFORE = 24          # 摘要：命中词前留几个字
SNIPPET_LEN = 110            # 摘要总长度（不含省略号）
TEXT_SCAN_MAX = 20000        # 截摘要最多看这么多字
TITLE_MAX = 200
SUB_MAX = 120
CONCURRENT = 4               # 同时最多几次搜索在跑
CHAT_CACHE_CHARS = 16000000  # 聊天缓存的总字数上限（原文 + 小写各算一份；中文约 2 字节/字，超过按最近最少用淘汰）
CHAT_FILE_MAX = 64 * 1024 * 1024   # 单个会话文件超过这么大不读（防止一次读爆内存），标 partial
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_WS = re.compile(r"\s+")
TYPE_RE = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
SOURCE_SCHEMA = {"q": {"type": "string", "max": Q_MAX}, "words": {"type": "array", "items": "string", "max": MAX_WORDS},
                 "limit": {"type": "integer", "min": 1, "max": MAX_LIMIT + 1}, "until": {"type": "number"}}
_sem = threading.BoundedSemaphore(CONCURRENT)


# ------------------------------------------------------------------ 关键词与匹配
def parse_words(q):
    """空格（含全角空格）分隔，大小写不敏感（casefold），去重，最多 MAX_WORDS 个、每个最多 WORD_MAX 字。不分词。"""
    out = []
    for w in _WS.split(_CTRL.sub(" ", str(q or "")).replace("\u3000", " ")):
        w = w.strip().casefold()[:WORD_MAX]
        if w and w not in out:
            out.append(w)
        if len(out) >= MAX_WORDS:
            break
    return out


def fold(*texts):
    return "\n".join(str(t or "") for t in texts).casefold()


def match(words, *texts):
    """全部关键词都出现（子串、大小写不敏感）。words 已经是 parse_words 的结果。"""
    if not words:
        return False
    hay = fold(*texts)
    return all(w in hay for w in words)


def expired(args):
    try:
        return time.time() >= float(args.get("until") or 0)
    except (TypeError, ValueError):
        return False


def clean_text(v, n):
    return _WS.sub(" ", _CTRL.sub(" ", str(v or ""))).strip()[:n]


def _positions(text, words):
    """text 里每个关键词出现的位置 [(start, end)]（原文下标）。lower() 不改变长度时直接用；否则逐字映射 casefold。"""
    low = text.lower()
    out = []
    if len(low) == len(text):
        for w in words:
            i = low.find(w)
            while i >= 0 and len(out) < 200:
                out.append((i, i + len(w)))
                i = low.find(w, i + len(w))
        if out:
            return sorted(out)
    full = text.casefold()
    if not any(w in full for w in words):
        return []
    cf, idx = [], []
    for i, ch in enumerate(text):
        c = ch.casefold()
        cf.append(c)
        idx.extend([i] * len(c))
    cfs = "".join(cf)
    for w in words:
        i = cfs.find(w)
        while i >= 0 and len(out) < 200:
            out.append((idx[i], idx[i + len(w) - 1] + 1))
            i = cfs.find(w, i + len(w))
    return sorted(out)


def _merge(spans):
    out = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def marks_of(text, words):
    """整段文字（标题这种短的）的命中位置 [[start, end], …]，已合并、排好。"""
    return _merge(_positions(text, words)) if text and words else []


def snippet(text, words):
    """-> (片段文字, [[start, end], …])：以第一个命中词为中心截 SNIPPET_LEN 字，前后被截掉的加「…」；位置是片段里的下标。
    片段是纯文字，前端按位置把每一段分别转义后再包 <mark>，不会注入 HTML。"""
    text = clean_text(text, TEXT_SCAN_MAX)
    if not text:
        return "", []
    pos = _positions(text, words) if words else []
    if not pos:
        cut = text[:SNIPPET_LEN]
        return cut + ("…" if len(text) > SNIPPET_LEN else ""), []
    first = pos[0][0]
    start = max(0, first - SNIPPET_BEFORE)
    end = min(len(text), start + SNIPPET_LEN)
    if end - start < SNIPPET_LEN:
        start = max(0, end - SNIPPET_LEN)
    pre = "…" if start > 0 else ""
    out = pre + text[start:end] + ("…" if end < len(text) else "")
    shift = len(pre) - start
    marks = [[max(a, start) + shift, min(b, end) + shift] for a, b in pos if b > start and a < end]
    return out, _merge(marks)


def safe_url(u):
    """只认同源相对地址（/ 开头，不是 //，没有反斜杠、空白、控制字符），其余一律丢掉。"""
    if not isinstance(u, str) or not u.startswith("/") or u.startswith("//") or len(u) > 500:
        return ""
    if "\\" in u or re.search(r"[\s\x00-\x1f\x7f]", u):
        return ""
    return u


# ------------------------------------------------------------------ 提供者登记
def register_source(stype, handler, label, order=50, provider=caps.CORE, requires_pack=""):
    """内核登记一个搜索提供者（包用 r.capability("search.source.<类型>", …)，见模块说明）。"""
    return caps.register(PREFIX + stype, handler, provider, desc="全局搜索提供者：" + label, label=label,
                         meta={"order": order, "requires_pack": requires_pack}, agent=False, schema=SOURCE_SCHEMA,
                         timeout=5)


def _pack_on(pid):
    try:
        return ext.enabled(pid)
    except Exception:
        return False


def providers():
    """[{type, label, order, cap, kind: direct|plugin}]：只含提供方已启用的；按 order、类型排。"""
    out, seen = [], set()
    for cap in caps.all_caps(PREFIX):
        stype = cap["name"][len(PREFIX):]
        meta = cap.get("meta") or {}
        if not TYPE_RE.fullmatch(stype) or not caps.provider_enabled(cap["provider"]):
            continue
        if meta.get("requires_pack") and not _pack_on(meta["requires_pack"]):
            continue
        try:
            order = float(meta.get("order", 50))
        except (TypeError, ValueError):
            order = 50.0
        seen.add(stype)
        out.append({"type": stype, "label": cap["label"] or caps.provider_name(cap["provider"]), "order": order,
                    "cap": cap, "kind": "direct"})
    for cap in caps.all_caps():
        prov = cap["provider"]
        if not prov.startswith("plugin:") or cap["mode"] != "read" or cap.get("risk") == "high":
            continue
        pid = prov[7:]
        if cap["name"] != pid + ".search" or not TYPE_RE.fullmatch(pid) or pid in seen:
            continue
        if not caps.provider_enabled(prov):
            continue
        seen.add(pid)
        out.append({"type": pid, "label": caps.provider_name(prov)[:20], "order": 90.0, "cap": cap, "kind": "plugin"})
    out.sort(key=lambda p: (p["order"], p["type"]))
    return out


# ------------------------------------------------------------------ 汇总
def _num(v):
    try:
        n = float(v)
        return int(n) if n == n and 0 <= n < 1e11 else 0
    except (TypeError, ValueError):
        return 0


def _clean_item(raw, stype, words):
    if not isinstance(raw, dict):
        return None
    title = clean_text(raw.get("title"), TITLE_MAX)
    text = raw.get("text")
    text = text if isinstance(text, str) else ""
    sub = clean_text(raw.get("sub"), SUB_MAX)
    hay = raw.get("hay")
    hay = hay if isinstance(hay, str) else ""
    if not (title or text):
        return None
    if not match(words, title, text[:TEXT_SCAN_MAX], sub, hay[:4000]):
        return None
    snip, smarks = snippet(text, words) if text else ("", [])
    it = {"type": stype, "id": clean_text(raw.get("id"), 160), "title": title or snip[:60],
          "title_marks": marks_of(title, words), "snippet": snip, "marks": smarks, "sub": sub,
          "sub_marks": marks_of(sub, words), "url": safe_url(raw.get("url")), "time": _num(raw.get("time"))}
    d = str(raw.get("date") or "")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        it["date"] = d
    return it


def _run_direct(p, args):
    cap = p["cap"]
    res = cap["handler"](dict(args), caps.Ctx(caps.CORE, cap))
    if isinstance(res, tuple) and len(res) == 2:
        if isinstance(res[0], int) and res[0] >= 300:
            raise RuntimeError("提供方返回 %s" % res[0])
        res = res[1]
    return res


def _run_plugin(p, args, left):
    params = {"q": args["q"]}
    sch = p["cap"].get("schema") or {}
    if "limit" in sch:
        params["limit"] = args["limit"]
    code, out = caps.call("core", p["cap"]["name"], params, timeout=max(0.2, left))
    if code != 200:
        raise RuntimeError("插件返回 %s" % code)
    return out


def search(q, types=None, limit=DEFAULT_LIMIT, budget=BUDGET):
    """-> dict：{ok, q, words, partial, took_ms, types:[{type,label}], groups:[{type,label,items,more,partial,ok,error?}]}"""
    t0 = time.monotonic()
    words = parse_words(q)
    allp = providers()
    avail = [{"type": p["type"], "label": p["label"]} for p in allp]
    want = [p for p in allp if not types or p["type"] in types]
    base = {"ok": True, "q": str(q or "")[:Q_MAX], "words": words, "types": avail, "groups": [], "partial": False}
    if not words or not want:
        base["took_ms"] = int((time.monotonic() - t0) * 1000)
        return base
    limit = max(1, min(MAX_LIMIT, int(limit or DEFAULT_LIMIT)))
    until = time.time() + budget
    args = {"q": base["q"], "words": list(words), "limit": limit, "until": until}
    box = {}

    def run(p):
        try:
            if p["kind"] == "plugin":
                box[p["type"]] = ("ok", _run_plugin(p, args, until - time.time()))
            else:
                box[p["type"]] = ("ok", _run_direct(p, args))
        except Exception as e:   # noqa: BLE001  一个提供方出错只影响它自己
            box[p["type"]] = ("err", e)

    threads = []
    for p in want:
        th = threading.Thread(target=run, args=(p,), daemon=True, name="search-" + p["type"])
        th.start()
        threads.append(th)
    deadline = t0 + budget
    for th in threads:
        th.join(max(0.0, deadline - time.monotonic()))
    groups, partial = [], False
    for p in want:
        g = {"type": p["type"], "label": p["label"], "items": [], "more": False, "partial": False, "ok": True}
        res = box.get(p["type"])
        if res is None:
            g.update(partial=True, error="超时")
            print("[search] 提供者 %s 超过 %.1f 秒，先返回已有结果" % (p["type"], budget), flush=True)
        elif res[0] == "err":
            g.update(ok=False, error="出错")
            print("[search] 提供者 %s 出错：%r" % (p["type"], res[1]), flush=True)
        else:
            out = res[1]
            rows = out.get("items") if isinstance(out, dict) else out
            rows = rows if isinstance(rows, (list, tuple)) else []
            if isinstance(out, dict):
                g["more"] = out.get("more") is True
                g["partial"] = out.get("partial") is True
            items = []
            for raw in list(rows)[:limit * 4 + 10]:
                it = _clean_item(raw, p["type"], words)
                if it:
                    items.append(it)
            if len(items) > limit:
                g["more"] = True
            g["items"] = items[:limit]
        partial = partial or g["partial"]
        if g["items"] or not g["ok"] or g["partial"]:
            groups.append(g)
    base.update(groups=groups, partial=partial, took_ms=int((time.monotonic() - t0) * 1000))
    return base


def parse_types(v):
    if isinstance(v, (list, tuple)):
        parts = v
    else:
        parts = str(v or "").split(",")
    out = []
    for t in parts:
        t = str(t).strip()
        if TYPE_RE.fullmatch(t) and t not in out:
            out.append(t)
    return out[:30]


def api_search(q):
    """GET /api/search?q=&types=&limit= -> (状态码, dict)。登录和 X-WB 由 handler 查。"""
    raw = (q.get("q") or [""])[0]
    if len(raw) > Q_MAX:
        return 400, {"ok": False, "msg": "搜索词太长（最多 %d 字）" % Q_MAX}
    lim = (q.get("limit") or [""])[0]
    try:
        limit = int(lim) if lim else DEFAULT_LIMIT
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError
    except ValueError:
        return 400, {"ok": False, "msg": "limit 要是 1–%d 的整数" % MAX_LIMIT}
    if not _sem.acquire(timeout=BUDGET):
        return 503, {"ok": False, "msg": "搜索太忙，稍后再试"}
    try:
        return 200, search(raw, parse_types((q.get("types") or [""])[0]), limit)
    finally:
        _sem.release()


# ------------------------------------------------------------------ 能力 search.query（Agent / 插件 / 规则都能用，只读）
def _cap_query(args, ctx):
    types = parse_types(args.get("types"))
    out = search(args["q"], types, args.get("limit") or DEFAULT_LIMIT)
    return {"ok": True, "q": out["q"], "partial": out["partial"], "took_ms": out.get("took_ms", 0),
            "types": out["types"],
            "groups": [{"type": g["type"], "label": g["label"], "more": g["more"], "partial": g["partial"],
                        "ok": g["ok"], "items": [{k: it[k] for k in ("id", "title", "snippet", "sub", "url", "time", "date")
                                                  if k in it} for it in g["items"]]}
                       for g in out["groups"]]}


caps.register("search.query", _cap_query, caps.CORE, timeout=5, label="全局搜索",
              desc="全局搜索：一次查导图节点、待办、日程、工作记录、聊天消息、文件、随手记（以及启用的插件提供的）。"
                   "关键词用空格分隔 = 都要有，大小写不敏感、不分词；返回按类型分组的条目（title、snippet 摘要、sub 出处、url 工作台相对地址、time）",
              schema={"q": {"type": "string", "required": True, "max": Q_MAX, "desc": "关键词，空格分隔"},
                      "types": {"type": ["array", "string"], "max": 30,
                                "desc": "只查这些类型（mindmap、todos、calendar、work_records、chat、files、notes…），逗号分隔或数组，可省=全部"},
                      "limit": {"type": "integer", "min": 1, "max": 20, "desc": "每类最多几条，默认 8"}})


# ================================================================== 内核提供者
def _sorted_hits(hits, limit):
    hits.sort(key=lambda it: -(it.get("time") or 0))
    return {"items": hits[:limit + 1], "more": len(hits) > limit}


# ---- 导图（标题、节点文字）：思维导图包停用时不参与 ----
_mm_cache = {}   # id -> (revision, updated, title, [(node_id, text)])


def _mm_doc(row):
    hit = _mm_cache.get(row["id"])
    if hit and hit[0] == row["revision"] and hit[1] == row["updated"]:
        return hit
    m = mindmap.mindmap_load(row["id"])
    val = (row["revision"], row["updated"], m["title"], [(n["id"], n["text"]) for n in m["nodes"]])
    if len(_mm_cache) > mindmap.MINDMAP_MAX_MAPS * 2:
        _mm_cache.clear()
    _mm_cache[row["id"]] = val
    return val


def _src_mindmap(args, ctx):
    words, limit = args["words"], args["limit"]
    hits, partial = [], False
    for row in mindmap.mindmap_list(include_virtual_main=False):
        if row.get("broken"):
            continue
        if expired(args):
            partial = True
            break
        try:
            _rev, upd, title, nodes = _mm_doc(row)
        except Exception:   # noqa: BLE001  一张坏了不影响别的
            continue
        base = "/?mode=mindmap&map=" + row["id"]
        if match(words, title):
            hits.append({"id": row["id"], "title": title, "sub": "导图 · %d 个节点" % len(nodes), "url": base, "time": upd})
        for nid, text in nodes:
            # 节点：关键词都在节点文字里；或者合起导图名才凑齐、但节点文字至少含一个（免得搜导图名把整张图的节点全列出来）
            ft = text.casefold()
            if match(words, text) or (any(w in ft for w in words) and match(words, text, title)):
                hits.append({"id": row["id"] + ":" + nid, "title": text, "sub": "导图：" + title,
                             "url": base + "&node=" + nid, "time": upd})
    out = _sorted_hits(hits, limit)
    out["partial"] = partial
    return out


# ---- 日历待办 ----
def _src_todos(args, ctx):
    words, limit = args["words"], args["limit"]
    hits = []
    for t in todos.todos_load():
        if not match(words, t["title"]):
            continue
        when = (t["due_date"] + (" " + t["due_time"] if t.get("due_time") else "")) if t.get("due_date") else "未定日期"
        sub = "待办 · " + when + (" · 已完成" if t.get("done") else "")
        url = "/?mode=home&todo=" + t["id"] + ("&date=" + t["due_date"] if t.get("due_date") else "")
        it = {"id": t["id"], "title": t["title"], "sub": sub, "url": url, "time": t.get("updated_at") or t.get("created_at")}
        if t.get("due_date"):
            it["date"] = t["due_date"]
        it["_done"] = bool(t.get("done"))
        hits.append(it)
    hits.sort(key=lambda it: (it["_done"], -(it.get("time") or 0)))   # 没完成的在前
    for it in hits:
        it.pop("_done", None)
    return {"items": hits[:limit + 1], "more": len(hits) > limit}


# ---- 其他日程来源（倒数日、各包的日程；待办和工作记录有自己的类型）----
CAL_SKIP = ("todos", "work_records")
CAL_BACK, CAL_AHEAD = 180, 365
_cal_cache = {"key": None, "at": 0.0, "events": []}
_cal_lock = threading.Lock()


def _cal_events(args):
    today = user_date()
    start, end = today - timedelta(days=CAL_BACK), today + timedelta(days=CAL_AHEAD)
    key = (start.isoformat(), tuple(s[0] for s in calhub.sources()))
    with _cal_lock:
        if _cal_cache["key"] == key and time.time() - _cal_cache["at"] < 60:
            return _cal_cache["events"], False
    events, partial = [], False
    for sid, name, _color, fn in calhub.sources():
        if sid in CAL_SKIP:
            continue
        if expired(args):
            partial = True
            break
        box = {}

        def one(fn=fn):
            try:
                box["r"] = fn(start, end)
            except Exception as e:   # noqa: BLE001
                box["e"] = e
        th = threading.Thread(target=one, daemon=True, name="search-cal-" + sid)
        th.start()
        th.join(max(0.05, min(calhub.SOURCE_TIMEOUT, float(args.get("until") or 0) - time.time())))
        if "r" not in box:
            partial = partial or th.is_alive()
            continue
        rows = box["r"] if isinstance(box["r"], (list, tuple)) else []
        for raw in list(rows)[:calhub.MAX_PER_SOURCE]:
            ev = calhub._clean(raw, start, end, sid)
            if ev:
                ev["source_name"] = name
                events.append(ev)
    if not partial:
        with _cal_lock:
            _cal_cache.update(key=key, at=time.time(), events=events)
    return events, partial


def _src_calendar(args, ctx):
    words, limit = args["words"], args["limit"]
    events, partial = _cal_events(args)
    today = user_today()
    hits = []
    for ev in events:
        if not match(words, ev["title"], ev.get("desc") or "", ev.get("source_name") or ""):
            continue
        hits.append({"id": ev["source"] + ":" + ev["id"], "title": ev["title"], "text": ev.get("desc") or "",
                     "sub": "%s · %s%s" % (ev.get("source_name") or ev["source"], ev["date"], (" " + ev["time"]) if ev["time"] else ""),
                     "url": ev["url"] or ("/?mode=home&date=" + ev["date"]), "date": ev["date"],
                     "hay": ev.get("source_name") or ""})
    # 离今天近的在前：先将来（日期升序），再过去（日期降序）
    hits = (sorted([h for h in hits if h["date"] >= today], key=lambda h: h["date"])
            + sorted([h for h in hits if h["date"] < today], key=lambda h: h["date"], reverse=True))
    return {"items": hits[:limit + 1], "more": len(hits) > limit, "partial": partial}


# ---- 工作记录 ----
def _src_work_records(args, ctx):
    words, limit = args["words"], args["limit"]
    notes_on = _pack_on("notes")
    hits = []
    for r in work_records.work_records_load():
        body = "\n".join(x for x in (r.get("content"), r.get("result"), r.get("next_step")) if x)
        if not match(words, r.get("customer_project"), body, r.get("category"), r.get("work_date"), r.get("reminder_date")):
            continue
        url = ("/?mode=notes&cat=work&id=wr-" + r["id"]) if notes_on else ("/?mode=records&hl=" + r["id"])
        sub = "工作记录 · %s · %s" % (r.get("work_date") or "", r.get("category") or "")
        if r.get("reminder_date"):
            sub += " · 提醒 " + r["reminder_date"]
        hits.append({"id": r["id"], "title": r.get("customer_project") or "未注明客户 / 项目", "text": body, "sub": sub,
                     "url": url, "time": r.get("updated_at") or r.get("created_at"), "date": r.get("work_date") or "",
                     "hay": " ".join(x for x in (r.get("category"), r.get("work_date"), r.get("reminder_date")) if x)})
    return _sorted_hits(hits, limit)


# ---- 聊天消息（含附件文件名）----
class _ChatCache(object):
    """会话文件 -> (签名, 消息表)（见 _chat_table）。
    按「mtime_ns/大小/inode」失效；总字数超过 CHAT_CACHE_CHARS 按最近最少用淘汰。一次只读一个文件。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = OrderedDict()
        self.chars = 0

    def get(self, path, st):
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        with self.lock:
            hit = self.data.get(path)
            if hit and hit[0] == sig:
                self.data.move_to_end(path)
                return hit[1]
        tab = _chat_table(path)
        with self.lock:
            old = self.data.pop(path, None)
            if old:
                self.chars -= old[1]["chars"]
            if tab["chars"] <= CHAT_CACHE_CHARS // 2:
                self.data[path] = (sig, tab)
                self.chars += tab["chars"]
                while self.chars > CHAT_CACHE_CHARS and len(self.data) > 1:
                    _p, (_s, t) = self.data.popitem(last=False)
                    self.chars -= t["chars"]
        return tab

    def clear(self):
        with self.lock:
            self.data.clear()
            self.chars = 0


_chat_cache = _ChatCache()


def _chat_table(path):
    """一个会话文件 -> 消息表：ids、ts、senders，原文和 casefold 后的文字各连成一整块（\x00 分隔，两块里每条的起点相同）。
    casefold 改变长度的少数字母（ß、ﬁ…）这条退回 lower()，保证两块对得上；一条消息只多占一份文字，不存 Python 小对象。"""
    with open(path, encoding="utf-8") as f:
        msgs = json.load(f)
    ids, ts, senders, origs, parts, starts = [], [], [], [], [], []
    pos = 0
    for m in msgs if isinstance(msgs, list) else ():
        if not isinstance(m, dict):
            continue
        text = m.get("text") if isinstance(m.get("text"), str) else ""
        fobj = m.get("file") if isinstance(m.get("file"), dict) else {}
        fname = fobj.get("name") if isinstance(fobj.get("name"), str) else ""
        if fname:
            text = (text + "\n" if text else "") + "[文件] " + fname
        if not text:
            continue
        try:
            mid = int(m.get("id"))
        except (TypeError, ValueError):
            continue
        text = text.replace("\x00", " ")
        cf = text.casefold()
        if len(cf) != len(text):
            cf = text.lower()
            if len(cf) != len(text):
                cf = text
        ids.append(mid)
        ts.append(_num(m.get("ts")))
        senders.append(str(m.get("from") or "")[:64])
        starts.append(pos)
        origs.append(text)
        parts.append(cf)
        pos += len(text) + 1
    del msgs
    return {"ids": ids, "ts": ts, "senders": senders, "orig": "\x00".join(origs), "blob": "\x00".join(parts),
            "starts": starts, "chars": pos * 2}


def _chat_text(tab, i):
    s = tab["starts"][i]
    e = tab["starts"][i + 1] - 1 if i + 1 < len(tab["starts"]) else len(tab["orig"])
    return tab["orig"][s:e]


def _chat_hits(tab, words, need, until):
    """从新到旧找同时含全部关键词的消息下标，最多 need 条。第一个（最长的）关键词在整块 blob 上 rfind（C 层面扫描，快）。"""
    blob, starts = tab["blob"], tab["starts"]
    w0 = max(words, key=len)
    rest = [w for w in words if w != w0]
    out, end, n = [], len(blob), 0
    while end > 0 and len(out) < need:
        p = blob.rfind(w0, 0, end)
        if p < 0:
            break
        i = bisect.bisect_right(starts, p) - 1
        s = starts[i]
        e = starts[i + 1] - 1 if i + 1 < len(starts) else len(blob)
        if p + len(w0) <= e and all(w in blob[s:e] for w in rest):
            out.append(i)
        end = s
        n += 1
        if n % 2000 == 0 and time.time() >= until:
            break
    return out


def _conv_names():
    names = {}
    for a in chat.CHAT_AGENTS:
        names[a[0]] = a[1]
    try:
        for g in chat.groups_load():
            names[g["id"]] = g.get("name") or g["id"]
    except Exception:   # noqa: BLE001
        pass
    return names


def _src_chat(args, ctx):
    words, limit, until = args["words"], args["limit"], float(args.get("until") or 0)
    names = _conv_names()
    convs = []
    for conv in chat.chat_convs():
        p = chat.chat_history_path(conv)
        try:
            st = os.stat(p)
        except OSError:
            continue
        convs.append((st.st_mtime, conv, p, st))
    convs.sort(key=lambda x: -x[0])          # 最近有消息的会话先查
    hits, partial = [], False
    for _mt, conv, p, st in convs:
        if time.time() >= until:
            partial = True
            break
        if st.st_size > CHAT_FILE_MAX:
            partial = True
            print("[search] 聊天文件 %s 太大（%d 字节），跳过" % (conv, st.st_size), flush=True)
            continue
        try:
            tab = _chat_cache.get(p, st)
        except (OSError, ValueError):
            continue
        for i in _chat_hits(tab, words, limit + 1, until):
            who = tab["senders"][i]
            who_name = "我" if who == "user" else (names.get(who) or who)
            cname = names.get(conv, conv)
            hits.append({"id": "%s:%d" % (conv, tab["ids"][i]), "title": cname, "text": _chat_text(tab, i),
                         "sub": "聊天 · " + who_name, "url": "/?mode=agent&view=chat&a=%s&msg=%d" % (conv, tab["ids"][i]),
                         "time": tab["ts"][i]})
    out = _sorted_hits(hits, limit)
    out["partial"] = partial
    return out


register_source("mindmap", _src_mindmap, "导图", order=10, requires_pack="mindmap")
register_source("todos", _src_todos, "待办", order=20)
register_source("calendar", _src_calendar, "日程", order=30)
register_source("work_records", _src_work_records, "工作记录", order=40)
register_source("chat", _src_chat, "聊天", order=50)


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore import calhub, chat, mindmap, todos, work_records  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.util import user_date, user_today  # noqa: E402
