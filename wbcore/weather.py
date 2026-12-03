"""天气（和风优先，open-meteo 其次，wttr.in 兜底）。

从 app.py 拆出的内核模块。
"""
import gzip
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math

from wbcore.config import STATE_DIR, INSTANCE, on_instance_change


# ---- 天气（和风优先，open-meteo 其次，wttr.in 兜底；10 分钟缓存，失败显示 —）----
# 城市在页面「系统设置 → 天气城市」里改（存进 workbench.json 的 "city"，和风与 open-meteo 共用经纬度）；没写时用下面的默认
DEFAULT_CITY = {"name": "北京", "lat": 39.9042, "lon": 116.4074}   # 通用默认；在 workbench.json 的 city 里改
_CITY = INSTANCE.get("city") or DEFAULT_CITY
CITY_NAME = _CITY["name"]   # 兼容旧名（启动时的值）；运行中用 city()/city_name()，页面换城市立即生效
CITY_LAT = _CITY["lat"]
CITY_LON = _CITY["lon"]


def city():
    return INSTANCE.get("city") or DEFAULT_CITY


def city_name():
    return city()["name"]
WX_CACHE = {"at": 0, "data": None}
WX_CODE = {0: "晴", 1: "多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾",
           51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨", 56: "冻雨", 57: "冻雨",
           61: "小雨", 63: "雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
           71: "小雪", 73: "雪", 75: "大雪", 77: "雪粒",
           80: "阵雨", 81: "阵雨", 82: "暴雨", 85: "阵雪", 86: "阵雪", 95: "雷阵雨"}

WX_CACHE_FILE = os.path.join(STATE_DIR, "weather.json")

def _wx_load_disk():
    try:
        with open(WX_CACHE_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("data") and time.time() - d.get("at", 0) < 10800:
            WX_CACHE["at"] = d["at"]
            WX_CACHE["data"] = d["data"]
    except Exception:
        pass

def _wx_save_disk():
    try:
        with open(WX_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"at": WX_CACHE["at"], "data": WX_CACHE["data"]}, f, ensure_ascii=False)
    except Exception:
        pass

# wttr.in 备用天气源：open-meteo 失败时用；天气状况英文->中文，WWO 天气码->WMO 码
WTTR_COND = {"Clear": "晴", "Sunny": "晴", "Partly cloudy": "多云", "Cloudy": "多云",
             "Overcast": "阴", "Mist": "雾", "Fog": "雾", "Light rain": "小雨",
             "Light rain shower": "阵雨", "Moderate rain": "雨", "Moderate rain at times": "雨",
             "Heavy rain": "大雨", "Heavy rain at times": "大雨", "Light snow": "小雪",
             "Moderate snow": "雪", "Heavy snow": "大雪", "Patchy snow possible": "阵雪",
             "Thundery outbreaks possible": "雷阵雨", "Blizzard": "大雪", "Freezing fog": "雾",
             "Patchy light rain": "小雨", "Patchy rain possible": "阵雨"}
WTTR_CODE = {113: 0, 116: 1, 119: 2, 122: 3, 143: 45, 248: 45, 260: 45, 176: 61,
             263: 61, 266: 61, 293: 61, 296: 61, 299: 63, 302: 63, 305: 65, 308: 65,
             359: 65, 179: 71, 182: 71, 185: 71, 227: 71, 230: 75, 317: 71, 320: 71,
             323: 71, 326: 71, 329: 75, 332: 75, 335: 75, 338: 75, 200: 95, 386: 95, 389: 95}

QW_KEY_FILE = os.path.join(STATE_DIR, "qweather_key")

def _qweather_key():
    try:
        with open(QW_KEY_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""

QW_HOST_FILE = os.path.join(STATE_DIR, "qweather_host")

def _qweather_host():
    try:
        with open(QW_HOST_FILE, encoding="utf-8") as f:
            h = f.read().strip()
        h = h.replace("https://", "").replace("http://", "").strip("/").strip()
        return h
    except Exception:
        return ""

# 和风天气图标码 -> WMO 码（只为取 WX_ICON 的图标；状况文字直接用和风的 text）
QW_CODE = {100: 0, 101: 1, 102: 1, 103: 2, 104: 3, 150: 45, 151: 45, 153: 45, 154: 45,
           300: 80, 301: 80, 302: 63, 303: 63, 304: 63, 305: 61, 306: 63, 307: 65, 308: 65,
           309: 65, 310: 65, 311: 65, 312: 65, 313: 65, 314: 65, 315: 65, 316: 65, 317: 65,
           318: 65, 350: 61, 351: 61, 399: 61, 400: 71, 401: 73, 402: 75, 403: 75, 404: 75,
           405: 75, 406: 75, 407: 75, 408: 75, 409: 75, 410: 75, 456: 71, 457: 71, 499: 71,
           500: 45, 501: 45, 502: 45, 503: 45, 504: 45, 507: 45, 508: 45, 509: 45, 510: 45,
           511: 45, 512: 45, 513: 45, 514: 45, 515: 45, 900: 95, 901: 95}

def _json_from_response(r):
    raw = r.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))

def _fetch_qweather():
    key = _qweather_key()
    host = _qweather_host()
    if not key or not host:
        return None
    c = city()
    try:
        headers = {"X-QW-Api-Key": key}
        req = urllib.request.Request(
            f"https://{host}/weather/v1/current/{c['lat']}/{c['lon']}?lang=zh", headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            now = _json_from_response(r)
        req = urllib.request.Request(
            f"https://{host}/weather/v1/daily/{c['lat']}/{c['lon']}?days=7&lang=zh", headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            fc = _json_from_response(r)
        cond = now.get("condition") or {}
        temp = now.get("temperature") or {}
        wind = now.get("wind") or {}
        speed = (wind.get("speed") or {})
        days = []
        for item in (fc.get("days") or [])[:7]:
            dt = item.get("daytime") or {}
            dcond = dt.get("condition") or {}
            try:
                icon = int(dcond.get("code") or 100)
            except Exception:
                icon = 100
            mx = (item.get("temperatureMax") or {}).get("value")
            mn = (item.get("temperatureMin") or {}).get("value")
            days.append({"date": (item.get("forecastStartTime") or "")[:10],
                         "max": round(float(mx)) if mx is not None else 0,
                         "min": round(float(mn)) if mn is not None else 0,
                         "code": QW_CODE.get(icon, 0),
                         "cond": dcond.get("text") or "未知"})
        try:
            t = round(float(temp.get("value")))
        except Exception:
            return None
        try:
            hum = round(float(now.get("humidity")) * 100)
        except Exception:
            hum = None
        try:
            ws = round(float(speed.get("value") or 0))
        except Exception:
            ws = 0
        try:
            icon = int(cond.get("code") or 100)
        except Exception:
            icon = 100
        print("[weather] qweather ok", flush=True)
        return {"temp": t, "cond": cond.get("text") or "未知", "hum": hum, "wind": ws,
                "code": QW_CODE.get(icon, 0), "days": days}
    except Exception as e:
        print(f"[weather] qweather fetch failed: {e!r}", flush=True)
        return None

def _fetch_openmeteo():
    c = city()
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={c['lat']}&longitude={c['lon']}"
           "&current=temperature_2m,weather_code,relative_humidity_2m,wind_speed_10m"
           "&daily=temperature_2m_max,temperature_2m_min,weather_code&timezone=Asia%2FShanghai&forecast_days=7")
    w = None
    last_err = None
    for _ in range(2):
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                d = _json_from_response(r)
            cur = d["current"]
            daily = d.get("daily", {})
            days = []
            for i in range(min(7, len(daily.get("time", [])))):
                days.append({"date": daily["time"][i],
                             "max": round(daily["temperature_2m_max"][i]),
                             "min": round(daily["temperature_2m_min"][i]),
                             "code": daily["weather_code"][i],
                             "cond": WX_CODE.get(daily["weather_code"][i], "未知")})
            w = {"temp": round(cur["temperature_2m"]), "cond": WX_CODE.get(cur["weather_code"], "未知"),
                 "hum": cur.get("relative_humidity_2m"), "wind": cur.get("wind_speed_10m"),
                 "code": cur["weather_code"], "days": days}
            break
        except Exception as e:
            last_err = e
            time.sleep(1)
    if w is None and last_err is not None:
        print(f"[weather] open-meteo fetch failed: {last_err!r}", flush=True)
    return w

def _fetch_wttr():
    try:
        c = city()
        req = urllib.request.Request("https://wttr.in/%s,%s?format=j1" % (c["lat"], c["lon"]),
                                     headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            d = _json_from_response(r)
        cur = (d.get("current_condition") or [{}])[0]
        desc = (cur.get("weatherDesc") or [{"value": ""}])[0].get("value", "")
        cond = WTTR_COND.get(desc, desc or "未知")
        try:
            wind = round(float(cur.get("windspeedKmph") or 0))
        except Exception:
            wind = 0
        days = []
        for item in (d.get("weather") or [])[:3]:
            hrs = item.get("hourly") or []
            mid = hrs[4] if len(hrs) > 4 else (hrs[0] if hrs else {})
            ddesc = (mid.get("weatherDesc") or [{"value": ""}])[0].get("value", "")
            try:
                code = int(mid.get("weatherCode") or 113)
            except Exception:
                code = 113
            days.append({"date": item.get("date", ""),
                         "max": round(float(item.get("maxtempC") or 0)),
                         "min": round(float(item.get("mintempC") or 0)),
                         "code": WTTR_CODE.get(code, 0),
                         "cond": WTTR_COND.get(ddesc, ddesc or "未知")})
        try:
            temp = round(float(cur.get("temp_C")))
        except Exception:
            return None
        try:
            hum = int(cur.get("humidity"))
        except Exception:
            hum = None
        try:
            wcode = int(cur.get("weatherCode") or 113)
        except Exception:
            wcode = 113
        return {"temp": temp, "cond": cond, "hum": hum, "wind": wind,
                "code": WTTR_CODE.get(wcode, 0), "days": days}
    except Exception as e:
        print(f"[weather] wttr.in fetch failed: {e!r}", flush=True)
        return None

def get_weather(force=False):
    now = time.time()
    if WX_CACHE["at"] == 0:
        _wx_load_disk()
    if not force and now - WX_CACHE["at"] < 600:
        return WX_CACHE["data"]
    w = _fetch_qweather()
    if w is None:
        w = _fetch_openmeteo()
    if w is None:
        w = _fetch_wttr()
    if w is None:
        if WX_CACHE["data"] is not None:
            WX_CACHE["at"] = now
            return WX_CACHE["data"]
        WX_CACHE["at"] = now
        WX_CACHE["data"] = None
        return None
    WX_CACHE["at"] = now
    WX_CACHE["data"] = w
    _wx_save_disk()
    return w


def _wx_refresh_loop():
    while True:
        try:
            get_weather(force=True)
        except Exception:
            pass
        time.sleep(600)

# ---- 页面「系统设置」：换城市、和风密钥与地址 ----
def _on_city_change(keys):
    """换了城市：旧城市的天气缓存作废，后台马上取新城市的。"""
    if "city" not in keys:
        return
    WX_CACHE.update(at=0, data=None)
    try:
        os.remove(WX_CACHE_FILE)
    except Exception:
        pass
    WX_CACHE["at"] = -1   # 别再从磁盘读旧城市的缓存
    threading.Thread(target=lambda: get_weather(force=True), daemon=True).start()


on_instance_change(_on_city_change)


def city_search(q):
    """按城市名找经纬度：有和风密钥先用和风城市搜索，再用 open-meteo（免费、支持中文）。返回最多 8 个。"""
    q = (q or "").strip()[:40]
    if not q:
        return []
    out = []
    key, host = _qweather_key(), _qweather_host()
    if key and host:
        try:
            req = urllib.request.Request("https://%s/geo/v2/city/lookup?location=%s&number=8&lang=zh"
                                         % (host, urllib.parse.quote(q)), headers={"X-QW-Api-Key": key})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = _json_from_response(r)
            for it in d.get("location") or []:
                out.append({"name": it.get("name") or "", "admin": " ".join(x for x in (it.get("adm1"), it.get("adm2")) if x and x != it.get("name")),
                            "country": it.get("country") or "", "lat": round(float(it["lat"]), 4), "lon": round(float(it["lon"]), 4)})
        except Exception as e:
            print("[weather] 和风城市搜索失败：%r" % e, flush=True)
    if not out:
        try:
            req = urllib.request.Request("https://geocoding-api.open-meteo.com/v1/search?name=%s&count=8&language=zh&format=json"
                                         % urllib.parse.quote(q), headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = _json_from_response(r)
            for it in d.get("results") or []:
                out.append({"name": it.get("name") or "", "admin": " ".join(x for x in (it.get("admin1"), it.get("admin2")) if x and x != it.get("name")),
                            "country": it.get("country") or "", "lat": round(float(it["latitude"]), 4), "lon": round(float(it["longitude"]), 4)})
        except Exception as e:
            print("[weather] open-meteo 城市搜索失败：%r" % e, flush=True)
            raise ValueError("城市搜索暂时连不上，可以直接填经纬度")
    return [x for x in out if x["name"]][:8]


def qweather_info():
    k = _qweather_key()
    return {"has": bool(k), "masked": (k[:4] + "••••••••" + k[-4:]) if len(k) > 10 else ("••••" if k else ""),
            "host": _qweather_host()}


def _write_small(path, value):
    if not value:
        if os.path.exists(path):
            os.remove(path)
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def qweather_save(key=None, host=None, clear=False):
    """key 为 None/空 = 不改；clear=True 清掉密钥（改回免费的 open-meteo）。"""
    if clear:
        _write_small(QW_KEY_FILE, "")
    elif key:
        key = key.strip()
        if len(key) > 200 or not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
            raise ValueError("密钥格式不对")
        _write_small(QW_KEY_FILE, key)
    if host is not None:
        h = host.strip().replace("https://", "").replace("http://", "").strip("/")
        if h and not re.fullmatch(r"[A-Za-z0-9.\-]{3,120}(:\d{1,5})?", h):
            raise ValueError("API Host 格式不对，形如 abc123.re.qweatherapi.com")
        _write_small(QW_HOST_FILE, h)
    WX_CACHE["at"] = 0
    threading.Thread(target=lambda: get_weather(force=True), daemon=True).start()


def qweather_test():
    if not _qweather_key() or not _qweather_host():
        return {"ok": False, "msg": "密钥和 API Host 都要填"}
    t0 = time.time()
    w = _fetch_qweather()
    if w is None:
        return {"ok": False, "msg": "和风没取到（看密钥和 Host 是否对应同一个账号），先用免费源顶着"}
    return {"ok": True, "msg": "连接正常（%.1f 秒），%s %s°" % (time.time() - t0, city_name(), w.get("temp"))}


def wx_watch_start():
    threading.Thread(target=_wx_refresh_loop, daemon=True).start()

# 天气代码 → 表情（七天预报用）
WX_ICON = {0: "☀️", 1: "🌤️", 2: "⛅", 3: "☁️", 45: "🌫️", 48: "🌫️",
           51: "🌦️", 53: "🌦️", 55: "🌦️", 56: "🌧️", 57: "🌧️",
           61: "🌧️", 63: "🌧️", 65: "⛈️", 66: "🌧️", 67: "🌧️",
           71: "🌨️", 73: "❄️", 75: "❄️", 77: "🌨️", 80: "🌧️", 81: "🌧️",
           82: "⛈️", 85: "🌨️", 86: "❄️", 95: "⛈️", 96: "⛈️", 99: "⛈️"}


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.views_assets import icon
