"""首页布局：每张首页卡片显示 / 隐藏、上下顺序（2026-11-30 新增）。

用户：「首页的展示内容用户可以自己设定吗」。设置存 data/home_layout.json（运行态，不进 Git），所有设备共用一份：
  {"version": 1, "visible": {卡片 id: bool}, "order": [卡片 id, …] 或 null（还没排过序）, "updated": 时间戳}
- visible 只记用户改过的；没记的按卡片的默认（现有卡片和新加的三张小卡默认都显示）。
- order 是用户排好的顺序。只在同一区域里比较先后（首页分四个区域，见 REGIONS），不在 order 里的卡片留在默认位置，
  所以以后新登记的卡片出现在它的默认位置，不会把用户排好的顺序打乱。
- 没有文件 / 文件坏了 / 字段形状不对：一律当没有设置，首页和改动前完全一样，不报错、不拖垮出页。
- 卡片目录（catalog）= 内核卡 + 已启用包登记的首页卡（r.home）+ 已启用用户插件 manifest 里的 cards。
  接口只接受目录里的 id；文件里已有、但现在不在目录里的 id（包停用了、插件删了）原样保留在文件里，只是不生效，
  再启用后原来的设置还在。
- 至少留一张：关掉之后一张都不显示的修改，接口返回 400「至少留一张卡片」。
- 旧的拖动排序原来存在浏览器 localStorage wbp_home_order_v1（只在那台设备有效）：首页第一次打开、服务器还没有
  order 时，页面把它 POST {migrate: true, order: […]} 搬过来一次（服务器已有 order 就不覆盖，幂等）；本地那份不删。
- 隐藏卡片只是首页不显示：插件本身照常运行，数据、接口、能力都不动。
- 只给浏览器（登录 + X-WB + 同源）改；不登记成 Agent 能力，Agent 不能改首页布局。
写入：进程内锁 + flock（data/home_layout.lock）+ 临时文件 fsync 后 os.replace，权限 0600。
"""
import json
import os
import re
import threading
import time

from wbcore import util as _util

ID_RE = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,79}\Z")
MAX_IDS = 200
REGIONS = (   # (区域, 弹窗里的小标题)；首页从上到下就是这个顺序
    ("grid", "顶部卡片区（可拖动）"),
    ("kpi", "指标行"),
    ("plugins", "我的插件卡片"),
    ("main", "下方大卡片"),
)
REGION_NAMES = dict(REGIONS)
# 内核卡：(id, 标题, 区域)；id 跟页面上 data-card 一致（旧 localStorage 排序里存的也是这些）
CORE_GRID = (("calendar", "日历"), ("countdown", "倒计时"), ("weather", "天气"), ("links", "快捷入口"),
             ("status", "插件与系统状态"))
CORE_MAIN = (("agents", "Agent"), ("memo", "便签"))
# 2026-12-02 新加的内核卡「Agent 最近做了什么」（wbcore/journal.py）：放在顶部卡片区最后（包的小卡后面），默认显示
CORE_GRID_TAIL = (("agent_actions", "Agent 最近做了什么"),)
_lock = threading.Lock()


def layout_file():
    return state_path("data", "home_layout.json")


def _lock_file():
    return state_path("data", "home_layout.lock")


# ---------------- 卡片目录 ----------------
def _pack_names():
    out = {}
    for pid, p in ext.PACKS.items():
        m = p.get("manifest") or {}
        out[pid] = str(m.get("name") or pid)[:40]
    return out


def catalog():
    """现在可用的全部首页卡片，按默认顺序：[{id, title, region, kind: core|pack|plugin, src, default_on, slot?, item?}]。
    出错的部分跳过（打印日志），不拖垮首页。"""
    out = []
    for cid, title in CORE_GRID:
        out.append({"id": cid, "title": title, "region": "grid", "kind": "core", "src": "内核", "default_on": True})
    packs = []
    try:
        names = _pack_names()
        for pid, it in ext.items_with_pack("home"):
            if it.get("slot") not in SLOT_REGION:
                continue
            packs.append({"id": it["cid"], "title": it.get("title") or names.get(pid, pid), "region": SLOT_REGION[it["slot"]],
                          "kind": "pack", "src": names.get(pid, pid), "default_on": bool(it.get("default_on", True)),
                          "slot": it["slot"], "item": it, "pack": pid})
    except Exception as e:
        print("[home_layout] 包卡片目录出错：%r" % (e,), flush=True)
    out += [p for p in packs if p["region"] == "grid"]
    for cid, title in CORE_GRID_TAIL:
        out.append({"id": cid, "title": title, "region": "grid", "kind": "core", "src": "内核", "default_on": True})
    out += [p for p in packs if p["region"] == "kpi"]
    try:
        for c in _ph.home_cards():
            out.append({"id": c["cid"], "title": c["title"], "region": "plugins", "kind": "plugin", "src": c["name"],
                        "default_on": True, "card": c})
    except Exception as e:
        print("[home_layout] 插件卡片目录出错：%r" % (e,), flush=True)
    core_main = dict(CORE_MAIN)
    out += [p for p in packs if p.get("slot") == "main1"]
    out.append({"id": "agents", "title": core_main["agents"], "region": "main", "kind": "core", "src": "内核", "default_on": True})
    out += [p for p in packs if p.get("slot") == "main2"]
    out.append({"id": "memo", "title": core_main["memo"], "region": "main", "kind": "core", "src": "内核", "default_on": True})
    seen, uniq = set(), []
    for c in out:   # 理论上不会重名（包卡 id 带 pack: 前缀、插件卡带 plugin: 前缀）；万一重了只留第一张
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        uniq.append(c)
    return uniq


SLOT_REGION = {"card": "grid", "kpi": "kpi", "main1": "main", "main2": "main"}


# ---------------- 读写 ----------------
def _clean(d):
    """文件内容 -> {"visible": {...}, "order": [...] 或 None}；形状不对的部分丢掉。"""
    out = {"visible": {}, "order": None}
    if not isinstance(d, dict):
        return out
    v = d.get("visible")
    if isinstance(v, dict):
        for k, x in list(v.items())[:MAX_IDS]:
            if isinstance(k, str) and ID_RE.match(k) and isinstance(x, bool):
                out["visible"][k] = x
    o = d.get("order")
    if isinstance(o, list):
        seen, lst = set(), []
        for k in o[:MAX_IDS]:
            if isinstance(k, str) and ID_RE.match(k) and k not in seen:
                seen.add(k)
                lst.append(k)
        out["order"] = lst
    return out


def load():
    try:
        with open(layout_file(), encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return _clean(None)
    except Exception as e:
        print("[home_layout] 设置文件读不了，按默认首页：%r" % (e,), flush=True)
        return _clean(None)
    return _clean(d)


def _save(s):
    _util.atomic_write_json(layout_file(), {"version": 1, "visible": s["visible"], "order": s["order"],
                                            "updated": int(time.time())}, mode=0o600, makedirs=True)


def _arrange(ids, order):
    """同一区域的默认顺序 ids 按用户 order 重排：在 order 里的占住它们在默认顺序里的那些位置、按 order 的先后填进去，
    不在 order 里的留在原位置（新卡片出现在默认位置）。"""
    pos = {k: i for i, k in enumerate(order or [])}
    listed = sorted([k for k in ids if k in pos], key=lambda k: pos[k])
    it = iter(listed)
    return [next(it) if k in pos else k for k in ids]


def effective(cat=None, s=None):
    """-> [目录项 + on]，按区域、区域里按生效顺序。"""
    cat = catalog() if cat is None else cat
    s = load() if s is None else s
    by = {c["id"]: c for c in cat}
    out = []
    for reg, _ in REGIONS:
        ids = [c["id"] for c in cat if c["region"] == reg]
        for k in _arrange(ids, s["order"]):
            c = dict(by[k])
            c["on"] = s["visible"].get(k, c["default_on"])
            out.append(c)
    return out


def visible_ids(cat=None):
    """出页用：{id: True} 只含显示的；读设置出错时按默认（全部默认显示的）。"""
    try:
        return {c["id"]: True for c in effective(cat) if c["on"]}
    except Exception as e:
        print("[home_layout] 读取失败，按默认首页：%r" % (e,), flush=True)
        return {c["id"]: True for c in (cat or catalog()) if c["default_on"]}


def _public(eff, s):
    return {"ok": True, "saved": s["order"] is not None,
            "cards": [{"id": c["id"], "title": c["title"], "region": c["region"], "region_name": REGION_NAMES[c["region"]],
                       "kind": c["kind"], "src": c["src"], "on": c["on"], "default_on": c["default_on"]} for c in eff],
            "regions": [{"id": r, "name": n} for r, n in REGIONS]}


def api_state():
    s = load()
    return _public(effective(None, s), s)


def api_post(payload):
    """POST /api/home/layout：
    {visible: {id: bool}, order: [id…]}（两个都可省；visible 只改给到的；order 可以只给一部分，没给的保持原来的相对位置）；
    {reset: true} 恢复默认；{migrate: true, order: [id…]} 把旧 localStorage 排序搬上来（服务器已有 order 就不动）。"""
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "要传 JSON 对象"}
    cat = catalog()
    known = {c["id"]: c for c in cat}
    with _lock, _util.FileLock(_lock_file()):
        s = load()
        if payload.get("reset") is True:
            # 恢复默认：目录里的设置全部去掉；不在目录里的（停用的包 / 删了的插件）原样留着
            s = {"visible": {k: v for k, v in s["visible"].items() if k not in known},
                 "order": [k for k in (s["order"] or []) if k not in known]}
            _save(s)
            return 200, _public(effective(cat, s), s)
        if payload.get("migrate") is True:
            o = payload.get("order")
            if not isinstance(o, list) or len(o) > MAX_IDS:
                return 400, {"ok": False, "msg": "order 要是列表"}
            out = _public(effective(cat, s), s)
            if s["order"] is not None:      # 已经有了：不覆盖（别的设备 / 之前已经搬过）
                out["migrated"] = False
                return 200, out
            seen, lst = set(), []
            for k in o:                     # 旧数据可能有不认识的，忽略
                if isinstance(k, str) and k in known and known[k]["region"] == "grid" and k not in seen:
                    seen.add(k)
                    lst.append(k)
            s["order"] = lst
            _save(s)
            out = _public(effective(cat, s), s)
            out["migrated"] = True
            return 200, out
        vis = payload.get("visible")
        order = payload.get("order")
        if vis is None and order is None:
            return 400, {"ok": False, "msg": "没有要改的（visible / order / reset）"}
        if vis is not None:
            if not isinstance(vis, dict) or len(vis) > MAX_IDS:
                return 400, {"ok": False, "msg": "visible 要是 {卡片 id: true/false}"}
            for k, x in vis.items():
                if k not in known:
                    return 400, {"ok": False, "msg": "没有这张卡片：%s" % str(k)[:80]}
                if not isinstance(x, bool):
                    return 400, {"ok": False, "msg": "visible 的值要是 true / false"}
        if order is not None:
            if not isinstance(order, list) or len(order) > MAX_IDS:
                return 400, {"ok": False, "msg": "order 要是卡片 id 列表"}
            if len(set(x for x in order if isinstance(x, str))) != len(order):
                return 400, {"ok": False, "msg": "order 里有重复或不是字符串的 id"}
            for k in order:
                if k not in known:
                    return 400, {"ok": False, "msg": "没有这张卡片：%s" % str(k)[:80]}
        new = {"visible": dict(s["visible"]), "order": s["order"]}
        if vis is not None:
            new["visible"].update(vis)
        if order is not None:
            old = list(s["order"] or [])
            given = set(order)
            # 没给到的目录卡片保持原来的生效顺序（按区域比较，所以接在后面即可）；不在目录里的旧 id 原样留着
            rest = [c["id"] for c in effective(cat, s) if c["id"] not in given]
            new["order"] = list(order) + rest + [k for k in old if k not in known]
        if not any(c["on"] for c in effective(cat, new)):
            return 400, {"ok": False, "msg": "至少留一张卡片，首页不能全空", "code": "need_one"}
        _save(new)
        return 200, _public(effective(cat, new), new)


# ---- 跨模块引用（放在文件末尾，避免循环导入）----
from wbcore.config import state_path  # noqa: E402
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.plugins import host as _ph  # noqa: E402
