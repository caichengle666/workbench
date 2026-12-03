"""插件与系统状态（首页「插件与系统状态」卡片、顶栏状态小标）。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math


# ---- 系统与服务状态 ----
def _svc_up(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA}, method="GET")
        with urllib.request.urlopen(req, timeout=6) as r:
            return r.status < 400
    except urllib.error.HTTPError as e:
        return e.code in (401, 403)
    except Exception:
        return False


def services():
    """要探测的线上服务：已启用插件包登记的（按 order，同名只留一个）+ workbench.json 里的 services。"""
    out, seen = [], set()
    for it in ext.items("service"):
        if it["name"] not in seen:
            seen.add(it["name"])
            u = ext.url_of(it["url"])
            if u:
                out.append((it["name"], u))
    return out + [(n, u) for n, u in SERVICES if n not in seen]


def _fetch_services():
    # 并行探测（2026-11-29）：原来逐个探、每个最多 6 秒，4 个服务挂了要 24 秒
    svcs = services()
    if not svcs:
        return []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, len(svcs)), thread_name_prefix="svc-probe") as pool:
        ups = list(pool.map(lambda nu: _svc_up(nu[1]), svcs))
    return [{"name": n, "up": up} for (n, _u), up in zip(svcs, ups)]


SERVICES_WAIT = 1.5   # 一份探测结果都没有（新装 / 缓存被删）时最多等这么久


def system_status():
    out = {"disks": []}
    for label, path in DISKS:
        try:
            u = shutil.disk_usage(path)
            out["disks"].append({"label": label, "total": u.total, "used": u.used,
                                 "pct": round(u.used / u.total * 100) if u.total else 0})
        except Exception:
            pass
    try:
        mem = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                k, _, v = line.partition(":")
                if k in ("MemTotal", "MemAvailable"):
                    mem[k] = int(v.split()[0]) * 1024
        tot, av = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
        out["mem"] = {"total": tot, "used": tot - av, "pct": round((tot - av) / tot * 100) if tot else 0}
    except Exception:
        out["mem"] = None
    try:
        with open("/proc/uptime", encoding="utf-8") as f:
            out["uptime_sec"] = int(float(f.read().split()[0]))
    except Exception:
        out["uptime_sec"] = 0
    # 先给缓存、过期后台再探（2026-11-29）：原来缓存一过期，这次请求就要同步等探测（上游超时时 6 秒起）
    out["services"] = swr("services", 120, _fetch_services, wait=SERVICES_WAIT)["data"] or []
    srcs = []
    for key, nm in [(it["key"], it["name"]) for it in ext.items("source")]:
        c = peek(key)
        srcs.append({"name": nm, "ok": bool(c.get("data")), "at": c.get("at", 0), "err": c.get("err", "")})
    out["sources"] = srcs
    out["plugins"] = plugin_status()
    return out


def plugin_status():
    """首页「插件与系统状态」里的插件行：已启用的内置插件包（带它的数据新鲜度）+ 我的插件（启用的、出错的、自动停用的）。
    每行 {id, name, kind, ok, warn, text, err, at}；点一行进插件页。出任何错都返回空表。"""
    rows = []
    try:
        by_pack = {}
        for pid, it in ext.items_with_pack("source"):
            by_pack.setdefault(pid, []).append(it)
        for p in ext.list_packs():
            if p["status"] == "error":
                rows.append({"id": p["id"], "name": p["name"], "kind": "内置", "ok": False, "warn": False,
                             "text": "出错", "err": p.get("last_error") or "", "at": 0})
                continue
            if p["status"] != "on":
                continue
            srcs = by_pack.get(p["id"]) or []
            ok, ats, errs = True, [], []
            for it in srcs:
                c = peek(it["key"])
                if not c.get("data"):
                    ok = False
                if c.get("err"):
                    errs.append("%s：%s" % (it["name"], c["err"]))
                ats.append(c.get("at") or 0)
            missing = [s["label"] for s in (p.get("settings") or []) if s.get("type") == "secret" and not s.get("has")]
            if missing:
                errs.insert(0, "还没填：" + "、".join(missing))
            rows.append({"id": p["id"], "name": p["name"], "kind": "内置", "ok": ok and not errs, "warn": ok and bool(errs),
                         "text": "", "err": "；".join(errs)[:300], "at": min(ats) if ats else 0, "has_src": bool(srcs)})
        st_text = {"on": "", "error": "出错", "auto_off": "已自动停用"}
        for p in _ph.list_plugins():
            if p.get("builtin") or p["status"] not in st_text:
                continue
            bad = p["status"] != "on"
            rows.append({"id": p["id"], "name": p["name"], "kind": "我的", "ok": not bad and not p.get("last_error"),
                         "warn": not bad and bool(p.get("last_error")), "text": st_text[p["status"]],
                         "err": (p.get("last_error") or "")[:300], "at": p.get("last_run") or 0})
    except Exception as e:
        print("[status] 插件状态出错：%r" % e, flush=True)
    return rows


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.plugins import packs as ext
from wbcore.config import DISKS, SERVICES, UA
from wbcore.remote import cached, peek, swr
from wbcore.plugins import host as _ph  # noqa: E402
