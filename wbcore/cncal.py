"""农历、法定节假日、二十四节气、节日倒计时。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone
from wbcore import util as _util
import functools


# ---- 农历与节日倒计时 ----
_LUNAR_MONTH = ["正月", "二月", "三月", "四月", "五月", "六月", "七月", "八月", "九月", "十月", "冬月", "腊月"]
_LUNAR_DAY = ["初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
              "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
              "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十"]


@functools.lru_cache(maxsize=4096)   # 纯函数，按日期记住（2026-11-29 提速：首页一次要算上百次，arm64 上几十毫秒）
def lunar_ymd(d):
    """阳历 date → (农历月 1–12, 日 1–30, 是否闰月)；算不出返回 None。
    统一用同目录的 lunar_python（6tail，MIT，天文算法；黄历也用它），原来的 lunardate 已删。"""
    try:
        from lunar_python import Solar
        l = Solar.fromYmd(d.year, d.month, d.day).getLunar()
        m, dd = l.getMonth(), l.getDay()
        if not (1 <= abs(m) <= 12 and 1 <= dd <= 30):
            return None
        return abs(m), dd, m < 0
    except Exception:
        return None


@functools.lru_cache(maxsize=1024)
def lunar_to_solar(y, m, dd):
    """农历 y 年 m 月 dd 日（非闰月）→ 阳历 date；算不出返回 None。"""
    try:
        from lunar_python import Lunar
        s = Lunar.fromYmd(y, m, dd).getSolar()
        return date(s.getYear(), s.getMonth(), s.getDay())
    except Exception:
        return None


def lunar_str(d):
    """阳历 date → 农历中文，如 九月廿七；算不出返回空。"""
    r = lunar_ymd(d)
    if not r:
        return ""
    s = _LUNAR_MONTH[r[0] - 1] + _LUNAR_DAY[r[1] - 1]
    return ("闰" + s) if r[2] else s


def lunar_day_str(d):
    """阳历 date → 当天农历日字：初一显示月份名（十月/冬月/腊月/正月…），其余显示初二/十五/廿三…；算不出返回空。"""
    r = lunar_ymd(d)
    if not r:
        return ""
    if r[1] == 1:
        nm = _LUNAR_MONTH[r[0] - 1]
        return ("闰" + nm) if r[2] else nm
    return _LUNAR_DAY[r[1] - 1]



def lunar_almanac(d):
    """阳历 date → 当天黄历（首页日历弹窗和 Agent 能力 calendar.almanac 共用，2026-12-04 从 views_home 抽出）：
    {lunar 农历月日, gz 干支, sx 生肖, yi 宜[...], ji 忌[...], cs 冲煞, cai 财神方位, zx 建除十二值星, ts 值神（吉凶）, pz 彭祖百忌}。
    用同目录的 lunar_python（6tail，MIT）；算不出直接抛异常，由调用方决定怎么降级。每次返回新的 dict / list。"""
    from lunar_python import Solar
    l = Solar.fromYmd(d.year, d.month, d.day).getLunar()
    return {
        "lunar": l.getMonthInChinese() + "月" + l.getDayInChinese(),
        "gz": "%s年 %s月 %s日" % (l.getYearInGanZhi(), l.getMonthInGanZhi(), l.getDayInGanZhi()),
        "sx": l.getYearShengXiao(),
        "yi": list(l.getDayYi()), "ji": list(l.getDayJi()),
        "cs": "冲%s 煞%s" % (l.getDayChongDesc(), l.getDaySha()),
        "cai": "财神" + l.getDayPositionCaiDesc(),
        "zx": l.getZhiXing(),
        "ts": "%s（%s）" % (l.getDayTianShen(), l.getDayTianShenLuck()),
        "pz": l.getPengZuGan() + " " + l.getPengZuZhi(),
    }

# ---- 节假日（7 大法定节假日）----
# 固定阳历：元旦 1/1、劳动节 5/1、国庆 10/1；清明 4/5（2026/2027 已核实，余年默认 4/5）
# 农历（经 lunar_ymd 换算）：春节正月初一、端午五月初五、中秋八月十五
_FIXED_HOLIDAYS = {(1, 1): "元旦", (5, 1): "劳动节", (10, 1): "国庆节"}
_QINGMING = {2026: (4, 5), 2027: (4, 5)}

def holiday_name(d):
    """阳历 date → 节假日名（元旦/春节/清明/劳动节/端午/中秋/国庆），不是返回 ''。"""
    if (d.month, d.day) in _FIXED_HOLIDAYS:
        return _FIXED_HOLIDAYS[(d.month, d.day)]
    qm, qd = _QINGMING.get(d.year, (4, 5))
    if (d.month, d.day) == (qm, qd):
        return "清明节"
    r = lunar_ymd(d)
    if r and not r[2]:      # 闰月里的同一天不算节
        name = {(1, 1): "春节", (5, 5): "端午节", (8, 15): "中秋节"}.get((r[0], r[1]))
        if name:
            return name
    return ""


# ---- 二十四节气（天文算法：太阳视黄经每 15° 一节气，NOAA/Meeus 低精度公式）----
# 已用 2026 全年 24 个节气核实（香港天文台＋农民历多源一致），全部命中。
_SOLAR_TERMS = [(315, "立春"), (330, "雨水"), (345, "惊蛰"), (0, "春分"), (15, "清明"), (30, "谷雨"),
                (45, "立夏"), (60, "小满"), (75, "芒种"), (90, "夏至"), (105, "小暑"), (120, "大暑"),
                (135, "立秋"), (150, "处暑"), (165, "白露"), (180, "秋分"), (195, "寒露"), (210, "霜降"),
                (225, "立冬"), (240, "小雪"), (255, "大雪"), (270, "冬至"), (285, "小寒"), (300, "大寒")]

def _julian_day(y, m, d, ut=0.0):
    """儒略日（UT 小时）。"""
    if m <= 2:
        y -= 1
        m += 12
    A = math.floor(y / 100)
    B = 2 - A + math.floor(A / 4)
    return math.floor(365.25 * (y + 4716)) + math.floor(30.6001 * (m + 1)) + d + B - 1524.5 + ut / 24.0

def _sun_longitude(jd):
    """太阳视黄经（度），0–360。"""
    T = (jd - 2451545.0) / 36525.0
    L0 = (280.46646 + T * (36000.76983 + T * 0.0003032)) % 360
    M = (357.52911 + T * (35999.05029 - T * 0.0001537)) % 360
    Mr = math.radians(M)
    C = (1.914602 - T * (0.004817 + T * 0.000014)) * math.sin(Mr) \
        + (0.019993 - T * 0.000101) * math.sin(2 * Mr) \
        + 0.000289 * math.sin(3 * Mr)
    omega = 125.04 - 1934.136 * T
    return (L0 + C - 0.00569 - 0.00478 * math.sin(math.radians(omega))) % 360

def solar_term_on(d):
    """阳历 date → 当天节气名（如 立冬），没有返回 ''。
    原理：取当天 00:00 CST（= 前一日 16:00 UTC）与次日 00:00 CST 的太阳黄经，
    若其间跨过某个 15° 倍数，则该节气落在当天。"""
    jd0 = _julian_day(d.year, d.month, d.day, ut=-8.0)
    jd1 = jd0 + 1.0
    l0 = _sun_longitude(jd0)
    l1 = _sun_longitude(jd1)
    if l1 < l0:
        l1 += 360
    for deg, name in _SOLAR_TERMS:
        t = deg if deg >= l0 else deg + 360
        if l0 <= t < l1:
            return name
    return ""


def next_festivals(today):
    """返回 [(名, 日期, 剩余天数)]：元旦与春节（取下一个）。"""
    out = []
    ny = date(today.year, 1, 1)
    if ny < today:
        ny = date(today.year + 1, 1, 1)
    out.append(("元旦", ny, (ny - today).days))
    for y in (today.year, today.year + 1):
        sf = lunar_to_solar(y, 1, 1)
        if sf and sf >= today:
            out.append(("春节", sf, (sf - today).days))
            break
    return out


# ---- 首页倒计时：内置节日可隐藏，自定义的可增删（2026-11-25）----
# 存在服务器 data/countdowns.json，所有设备看到的一样；以前只存在浏览器 localStorage，首页 JS 会把旧数据搬过来一次。
BUILTIN_FESTIVALS = ("元旦", "春节")
CD_MAX_ITEMS = 50
CD_NAME_MAX = 20
_CD_LOCK = threading.Lock()


def _cd_file():
    from wbcore.config import state_path   # 运行时读，测试可改 config.BASE
    return state_path("data", "countdowns.json")


def _cd_clean(raw):
    """校验并整理：返回 (数据, 错误)。错误非空时数据为 None。"""
    if not isinstance(raw, dict):
        return None, "格式不对"
    hidden = raw.get("hidden", [])
    items = raw.get("items", [])
    if not isinstance(hidden, list) or not isinstance(items, list):
        return None, "格式不对"
    h = []
    for x in hidden:
        if x in BUILTIN_FESTIVALS and x not in h:
            h.append(x)
    if len(items) > CD_MAX_ITEMS:
        return None, "最多 %d 个自定义倒计时" % CD_MAX_ITEMS
    out = []
    for it in items:
        if not isinstance(it, dict):
            return None, "格式不对"
        nm = str(it.get("name") or "").strip()
        ds = str(it.get("date") or "").strip()
        if not nm:
            return None, "名称不能为空"
        if len(nm) > CD_NAME_MAX:
            return None, "名称最多 %d 个字" % CD_NAME_MAX
        try:
            d = date.fromisoformat(ds)
        except (TypeError, ValueError):
            return None, "「%s」的日期不对" % nm
        if not 1900 <= d.year <= 2200:
            return None, "「%s」的日期不对" % nm
        out.append({"name": nm, "date": d.isoformat()})
    return {"hidden": h, "items": out}, ""


def countdown_load():
    """{"hidden": [...], "items": [{"name","date"}], "saved": bool}；文件坏了按空的算，不影响首页。"""
    try:
        with open(_cd_file(), encoding="utf-8") as f:
            d, err = _cd_clean(json.load(f))
        if d is not None:
            d["saved"] = True
            return d
    except Exception:
        pass
    return {"hidden": [], "items": [], "saved": False}


def countdown_save(raw):
    d, err = _cd_clean(raw)
    if d is None:
        return None, err
    path = _cd_file()
    with _CD_LOCK:
        _util.atomic_write_json(path, d, mode=None, indent=1, fsync=False, makedirs=True)
    d["saved"] = True
    return d, ""


def countdown_rows(today, cfg=None):
    """首页显示的行：[(名, date, 剩余天数, 是否内置)]。内置在前（去掉隐藏的），自定义按日期排。"""
    cfg = cfg or countdown_load()
    hid = set(cfg.get("hidden") or [])
    rows = [(nm, dt, n, True) for nm, dt, n in next_festivals(today) if nm not in hid]
    cus = []
    for it in cfg.get("items") or []:
        try:
            dt = date.fromisoformat(it["date"])
        except Exception:
            continue
        cus.append((it["name"], dt, (dt - today).days, False))
    cus.sort(key=lambda r: (r[2] < 0, abs(r[2])))   # 未到的按近到远，已过的放后面
    return rows + cus


def countdown_next(today, cfg=None):
    """顶栏小标用：最近一个还没过的（含今天）；都没有就 None。"""
    up = [r for r in countdown_rows(today, cfg) if r[2] >= 0]
    return min(up, key=lambda r: r[2]) if up else None
