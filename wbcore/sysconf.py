"""「系统设置」页：工作台自己的配置（名称、天气城市、和风、外部链接、状态监控、提醒与简报）。

原则：每样配置归它的主人——插件自己的参数和密钥在各插件页里改；这里只放内核自己的。
改动写进 workbench.json（只改给到的键，其余原样保留），内存里立即更新，全站跟着变，不用重启。
环境变量（WB_BRIEF_HOUR、WB_NOTIFY_AGENT）有值时优先，页面上会标出来。
"""
import os
import re

SECTIONS = ("basic", "city", "links", "monitor", "notify")


def system_info():
    hour_env = os.environ.get("WB_BRIEF_HOUR", "").strip()
    agent_env = os.environ.get("WB_NOTIFY_AGENT", "").strip()
    c = city()
    cfg = []   # 有参数/密钥的插件：指去它们自己的页面
    try:
        for p in _ph.list_plugins():
            if p.get("settings") and p.get("status") in ("on", "off"):
                cfg.append({"id": p["id"], "name": p["name"], "on": p["status"] == "on",
                            "missing": sum(1 for s in p["settings"] if s.get("type") == "secret" and not s.get("has"))})
    except Exception:
        pass
    return {
        "title": app_title(), "short_name": app_short(), "owner": owner(),
        "city": {"name": c["name"], "lat": c["lat"], "lon": c["lon"]},
        "qweather": qweather_info(),
        "quick_links": [list(x) for x in QUICK_LINKS],
        "services": [list(x) for x in SERVICES],
        "pack_services": [{"name": n, "url": u} for n, u in services() if (n, u) not in [tuple(x) for x in SERVICES]],
        "disks": [list(x) for x in DISKS],
        "brief_hour": brief_hour(), "brief_env": bool(hour_env),
        "notify_agent": notify_agent(), "notify_env": bool(agent_env),
        "agents": [{"id": a[0], "name": a[1]} for a in CHAT_AGENTS],
        "has_brief": bool(ext.items("brief")),
        "plugin_cfg": cfg,
    }


def _rows(v, n, what):
    if not isinstance(v, list) or len(v) > 50:
        raise ValueError("%s格式不对（最多 50 条）" % what)
    out = []
    for i, r in enumerate(v):
        if not isinstance(r, (list, tuple)) or len(r) < n:
            raise ValueError("%s第 %d 条不完整" % (what, i + 1))
        r = [str(x if x is not None else "").strip()[:300] for x in r[:n]]
        if not r[0]:
            raise ValueError("%s第 %d 条没写名称" % (what, i + 1))
        out.append(r)
    return out


def _url_ok(u):
    return bool(re.fullmatch(r"https?://[^\s/$.?#][^\s]*", u or ""))


def system_save(section, v):
    """返回保存后的 system_info()；值不对抛 ValueError（人话）。"""
    if section not in SECTIONS or not isinstance(v, dict):
        raise ValueError("不认识的设置")
    ch = {}
    if section == "basic":
        t = str(v.get("title") or "").strip()
        s = str(v.get("short_name") or "").strip()
        if not t or len(t) > 40:
            raise ValueError("工作台名称要 1–40 个字")
        if len(s) > 12:
            raise ValueError("简称最多 12 个字（手机桌面图标下显示）")
        o = str(v.get("owner") or "").strip()
        if len(o) > 60:
            raise ValueError("给 Agent 的身份说明最多 60 个字")
        ch = {"title": t, "short_name": s or t[:12], "owner": o}
    elif section == "city":
        name = str(v.get("name") or "").strip()
        try:
            lat, lon = float(v.get("lat")), float(v.get("lon"))
        except Exception:
            raise ValueError("经纬度要填数字")
        if not name or len(name) > 20:
            raise ValueError("城市名要 1–20 个字")
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("经纬度超出范围")
        ch = {"city": {"name": name, "lat": round(lat, 4), "lon": round(lon, 4)}}
    elif section == "links":
        rows = _rows(v.get("quick_links"), 3, "外部链接")
        for i, r in enumerate(rows):
            if not _url_ok(r[1]):
                raise ValueError("外部链接第 %d 条（%s）的地址要 http:// 或 https:// 开头" % (i + 1, r[0]))
        ch = {"quick_links": rows}
    elif section == "monitor":
        svc = _rows(v.get("services"), 2, "监控的服务")
        for i, r in enumerate(svc):
            if not _url_ok(r[1]):
                raise ValueError("监控服务第 %d 条（%s）的地址要 http:// 或 https:// 开头" % (i + 1, r[0]))
        disks = _rows(v.get("disks"), 2, "磁盘")
        for i, r in enumerate(disks):
            if not r[1].startswith("/"):
                raise ValueError("磁盘第 %d 条（%s）的挂载点要以 / 开头" % (i + 1, r[0]))
            if not os.path.isdir(r[1]):
                raise ValueError("磁盘第 %d 条：本机没有 %s 这个目录" % (i + 1, r[1]))
        ch = {"services": svc, "disks": disks or None}
    elif section == "notify":
        try:
            h = int(v.get("brief_hour"))
        except Exception:
            raise ValueError("简报时间要选 0–23 点")
        if not 0 <= h <= 23:
            raise ValueError("简报时间要选 0–23 点")
        a = str(v.get("notify_agent") or "").strip()
        if a not in [x[0] for x in CHAT_AGENTS]:
            raise ValueError("没有这个 Agent")
        ch = {"brief_hour": h, "notify_agent": a}
    instance_update(ch)
    if section == "monitor":
        import threading   # 后台重新探测一次，首页状态卡片很快就是新列表
        threading.Thread(target=lambda: cached("services", 120, _fetch_services, force=True), daemon=True).start()
    return system_info()


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.plugins import host as _ph  # noqa: E402
from wbcore.chat import CHAT_AGENTS  # noqa: E402
from wbcore.config import (DISKS, QUICK_LINKS, SERVICES, app_short, app_title, brief_hour,  # noqa: E402
                           instance_update, notify_agent, owner)
from wbcore.remote import cached  # noqa: E402
from wbcore.system import _fetch_services, services  # noqa: E402
from wbcore.weather import city, qweather_info  # noqa: E402
