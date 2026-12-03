"""导航固定：每个一级入口是否显示在「PC 侧栏」和「手机底栏」（2026-11-28 新增）。

设置存 data/nav_pins.json（运行态，不进 Git），多设备共用一份：
  {"version": 1, "pc": {key: bool}, "mobile": {key: bool}, "updated": 时间戳}
- 没有文件、文件坏了、字段形状不对：一律回到默认，不报错、不拖垮出页。
- pc：只记用户改过的键；没记的按默认（内核入口和插件包入口显示，用户插件页面不显示）——没有设置时 PC 侧栏和改动前完全一样。
- mobile：第一次改手机设置时把当时的默认整份落盘，之后没记的键算「不固定」，
  这样以后新启用的包不会把底栏挤乱；没有 mobile 设置时默认 = 内核/插件包一级入口里前 N 个已启用的（N = 固定位数）。
- 底栏 = 首页 + 前 N 个已固定（按侧栏顺序）+「更多」；「更多」抽屉复用侧栏，列出其余已启用入口和设置等。
- 固定位数 N（2026-11-28 新增）：字段 mobile_slots，默认 SLOTS_DEFAULT=4，范围 1–6（越界截到边界）；
  旧文件没有这个字段、或类型不对 → 按 4。「恢复默认」删文件，N 回到 4。
- 内核兜底：首页在 PC 侧栏和手机底栏都锁定显示；插件页在 PC 侧栏锁定显示；设置在侧栏底部图标区，
  手机「更多」抽屉顶部也一直有，不能被关掉。停用的包/插件不会出现在导航里，开关置灰、接口拒绝修改。
- 只是取消固定，不会停用插件；没固定的入口在插件页「导航显示」里都有「打开」。
写入：进程内锁 + flock 文件锁 + 临时文件 fsync 后 os.replace，权限 0600。
"""
import json
import os
import re
import threading
import time

from wbcore import util as _util

SLOTS_DEFAULT, SLOTS_MIN, SLOTS_MAX = 4, 1, 6   # 手机底栏固定位（不含首页、更多）
BAR_MAX = SLOTS_DEFAULT   # 旧名字留着（只读兼容），实际数量看 slots()
LOCK_PC = ("home", "plugins")
LOCK_MOBILE = ("home",)
DEVICES = ("pc", "mobile")
KEY_RE = re.compile(r"(?:plugin:)?[a-z][a-z0-9_]{0,31}")
CORE_EXTRA = [  # 侧栏里 nav_items 之后的内核入口（改动前就在这个位置）
    {"key": "records", "url": "/?mode=records", "title": "工作记录档案", "short": "记录", "icon": "note"},
    {"key": "plugins", "url": "/?mode=plugins", "title": "插件", "short": "插件", "icon": "plug"},
]
_lock = threading.Lock()
RECORDS_TO = "/?mode=notes&cat=work"   # 随手记启用时旧档案的去处（随手记的工作记录分类）


def records_merged():
    """随手记启用时，「工作记录档案」并入随手记：导航和「导航显示」都不列它，/?mode=records 302 到 RECORDS_TO。
    数据（work_records.json）、/api/work-records*、Agent 的 work_records 数据源都不动；随手记停用时一切照旧。"""
    try:
        return ext.enabled("notes")
    except Exception:
        return False


def pins_file():
    return state_path("data", "nav_pins.json")


def _lock_file():
    return state_path("data", "nav_pins.lock")


def _FileLock():
    return _util.FileLock(_lock_file())


def _clean_map(v):
    if not isinstance(v, dict):
        return None
    return {k: bool(x) for k, x in v.items() if isinstance(k, str) and KEY_RE.fullmatch(k) and isinstance(x, bool)}


def load():
    """读设置；任何问题都回到默认（空设置）。"""
    try:
        with open(pins_file(), encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        print("[nav_pins] 设置文件读不了，按默认导航：%r" % e, flush=True)
        return {}
    if not isinstance(d, dict):
        return {}
    out = {}
    n = d.get("mobile_slots")
    if isinstance(n, int) and not isinstance(n, bool):
        out["mobile_slots"] = clamp_slots(n)
    for dev in DEVICES:
        m = _clean_map(d.get(dev))
        if m is not None:
            out[dev] = m
    return out


def clamp_slots(n):
    return max(SLOTS_MIN, min(SLOTS_MAX, int(n)))


def slots(pins=None):
    pins = load() if pins is None else pins
    return pins.get("mobile_slots", SLOTS_DEFAULT)


def _doc(pins):
    doc = {"version": 1, "pc": pins.get("pc") or {}, "updated": int(time.time())}
    for k in ("mobile", "mobile_slots"):
        if k in pins:
            doc[k] = pins[k]
    return doc


def _save(d):
    _util.atomic_write_json(pins_file(), d, indent=1, sort_keys=True, makedirs=True)


def catalog():
    """所有可固定的一级入口，按侧栏顺序；含已停用的（enabled=False，导航里不显示）。"""
    rows = [(n["order"], 0, i, dict(n, kind="core", enabled=True, pack="")) for i, n in enumerate(CORE_NAV)]
    for i, (order, pid, it, on) in enumerate(ext.nav_catalog()):
        rows.append((order, 1, i, dict(it, kind="pack", enabled=on, pack=pid)))
    out = [r[3] for r in sorted(rows, key=lambda r: (r[0], r[1], r[2]))]
    seen = set(e["key"] for e in out)
    if records_merged():
        seen.add("records")
    for c in CORE_EXTRA:
        if c["key"] not in seen:
            out.append(dict(c, kind="core", enabled=True, pack=""))
    try:
        ups = _ph.menu_plugins()
    except Exception:
        ups = []
    for p in ups:
        out.append({"key": "plugin:" + p["id"], "url": "/?mode=plugins&view=" + p["id"], "title": p["title"],
                    "short": p["title"][:4], "icon": "plug", "kind": "plugin", "enabled": bool(p["on"]), "pack": ""})
    return out


def _default_pc(e):
    return e["kind"] != "plugin"


def resolve(pins=None, cat=None):
    """-> (entries, pc_keys, bar_keys)。entries 带 pc/mobile/locked_*；pc_keys/bar_keys 只含已启用的。"""
    pins = load() if pins is None else pins
    cat = catalog() if cat is None else cat
    pcm = pins.get("pc") or {}
    mm = pins.get("mobile")
    n = slots(pins)
    if mm is None:
        cand = [e["key"] for e in cat if e["enabled"] and e["key"] != "home" and e["key"] not in ("records", "plugins")
                and e["kind"] != "plugin"]
        mm = dict((k, True) for k in cand[:n])
    ents = []
    for e in cat:
        k = e["key"]
        pc = True if k in LOCK_PC else bool(pcm.get(k, _default_pc(e)))
        mob = True if k in LOCK_MOBILE else bool(mm.get(k, False))
        ents.append(dict(e, pc=pc, mobile=mob, locked_pc=k in LOCK_PC, locked_mobile=k in LOCK_MOBILE))
    pc_keys = [e["key"] for e in ents if e["enabled"] and e["pc"]]
    bar_keys = [e["key"] for e in ents if e["enabled"] and e["mobile"] and e["key"] != "home"][:n]
    return ents, pc_keys, bar_keys


def set_pin(key, device, on):
    """改一个开关。-> (http 状态码, 结果)。"""
    if device not in DEVICES:
        return 400, {"ok": False, "msg": "device 只能是 pc 或 mobile"}
    if not isinstance(on, bool):
        return 400, {"ok": False, "msg": "on 必须是 true/false"}
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        return 400, {"ok": False, "msg": "入口 id 不对"}
    with _lock, _FileLock():
        cat = catalog()
        e = next((x for x in cat if x["key"] == key), None)
        if not e:
            return 400, {"ok": False, "msg": "没有这个入口"}
        if not e["enabled"]:
            return 400, {"ok": False, "msg": "这个插件已停用，先启用再设置导航"}
        if (key in LOCK_PC and device == "pc") or (key in LOCK_MOBILE and device == "mobile"):
            if not on:
                return 400, {"ok": False, "msg": "内核入口始终显示，不能取消"}
        pins = load()
        if device == "mobile" and "mobile" not in pins:   # 第一次改手机：把当时的默认整份落盘
            ents, _, _ = resolve(pins, cat)
            pins["mobile"] = dict((x["key"], x["mobile"]) for x in ents)
        m = dict(pins.get(device) or {})
        m[key] = on
        pins[device] = m
        _save(_doc(pins))
        return 200, api_state(pins, cat)


def set_slots(n):
    """改手机底栏固定位数。整数越界截到 1–6；不是整数 → 400。"""
    if not isinstance(n, int) or isinstance(n, bool):
        return 400, {"ok": False, "msg": "mobile_slots 必须是整数（%d–%d）" % (SLOTS_MIN, SLOTS_MAX)}
    with _lock, _FileLock():
        pins = load()
        pins["mobile_slots"] = clamp_slots(n)
        _save(_doc(pins))
        return 200, api_state(pins)


def reset():
    with _lock, _FileLock():
        try:
            os.remove(pins_file())
        except FileNotFoundError:
            pass
    return 200, api_state()


def api_state(pins=None, cat=None):
    pins = load() if pins is None else pins
    ents, pc_keys, bar_keys = resolve(pins, cat)
    descs = ext.pack_descs()
    out = []
    for e in ents:
        out.append({"id": e["key"], "title": e["title"], "short": e.get("short") or e["title"], "url": e["url"],
                    "kind": e["kind"], "pack": e.get("pack") or "", "enabled": e["enabled"], "pc": e["pc"], "mobile": e["mobile"],
                    "locked_pc": e["locked_pc"], "locked_mobile": e["locked_mobile"],
                    "desc": descs.get(e.get("pack") or "", "") if e["kind"] == "pack" else
                    ("内核入口" if e["kind"] == "core" else "用户插件页面"),
                    "icon": icon(e.get("icon") or e["key"])})
    return {"ok": True, "entries": out, "pc": pc_keys, "bar": ["home"] + bar_keys, "bar_max": slots(pins),
            "mobile_slots": slots(pins), "mobile_slots_min": SLOTS_MIN, "mobile_slots_max": SLOTS_MAX}


def api_post(payload):
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "bad json"}
    if payload.get("reset") is True:
        return reset()
    if "mobile_slots" in payload:
        return set_slots(payload.get("mobile_slots"))
    return set_pin(payload.get("id"), payload.get("device"), payload.get("on"))


# ---- 跨模块引用（放在文件末尾，避免循环导入）----
from wbcore.plugins import packs as ext  # noqa: E402
from wbcore.plugins import host as _ph  # noqa: E402
from wbcore.config import state_path  # noqa: E402
from wbcore.views_assets import CORE_NAV, icon  # noqa: E402
