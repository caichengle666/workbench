"""背景图：Bing 壁纸本地图库。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone

from wbcore.config import STATE_DIR
from wbcore.util import _save_json_file


# ---- 背景图：Bing 壁纸本地图库 ----
# Bing 接口只给最近约 15 天。服务器每天把新图下载进 bg_archive/ 慢慢攒，最多留 BG_KEEP 张（默认 365），
# 页面从全部已下载的图里轮换。index.json 记标题/版权/日期；图片文件名 <key>_<尺寸>.jpg。
BG_CACHE_FILE = os.path.join(STATE_DIR, "daily_bg.json")   # 旧版缓存，只在图库为空时兜底
BG_DIR = os.path.join(STATE_DIR, "bg_archive")
BG_INDEX = os.path.join(BG_DIR, "index.json")
try:
    BG_KEEP = max(15, int(os.environ.get("WB_BG_KEEP", "365")))
except Exception:
    BG_KEEP = 365
BING_API = "https://www.bing.com/HPImageArchive.aspx?format=js&idx={idx}&n=8&mkt={mkt}"
BG_MARKETS = ("zh-CN", "en-US", "en-GB", "de-DE", "fr-FR", "en-IN", "en-AU")  # zh-CN 在前，标题用中文
BG_SIZES = ("1920x1080", "768x1280")
# 让 Bing 直接给压缩过的图（qlt 参数）：1920 那张从 ~340KB 降到 ~140KB，毛玻璃下看不出差别。
BG_QLT = {"1920x1080": 55, "768x1280": 60}
BG_LITE_VER = 1                 # 图库 index.json 里记 lite 版本；老的大图在下次后台更新时换成压缩版
BG_LITE_MAX = 200 * 1024        # 超过这个大小的旧图才重下
_bg_lock = threading.Lock()
_bg_state = {"running": False, "tried": 0.0}

def _bg_today():
    """壁纸「今天」：2026-12-06 起按用户设备时区（util.user_today，没上报 = 北京）。"""
    from wbcore.util import user_today
    return user_today()

def _bg_load():
    try:
        with open(BG_INDEX, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("items"), list):
            return d
    except Exception:
        pass
    return {"date": "", "items": []}

def _bg_save(d):
    os.makedirs(BG_DIR, exist_ok=True)
    _save_json_file(BG_INDEX, d)

def _bg_file(key, size):
    return os.path.join(BG_DIR, "%s_%s.jpg" % (key, size))

def _bg_have(key):
    return all(os.path.isfile(_bg_file(key, z)) for z in BG_SIZES)

def _bg_refresh():
    """拉 Bing 各地区最近 15 天 → 合并进图库 → 下载缺的图 → 超出上限删最旧。后台线程跑。"""
    try:
        got, first = [], ""
        for mkt in BG_MARKETS:
            for idx in (0, 7):
                try:
                    req = urllib.request.Request(BING_API.format(idx=idx, mkt=mkt), headers={"User-Agent": "Mozilla/5.0"})
                    d = json.load(urllib.request.urlopen(req, timeout=8))
                except Exception:
                    continue
                for im in d.get("images") or []:
                    base = im.get("urlbase") or ""
                    key = re.sub(r"[^A-Za-z0-9.]", "", base.split("id=")[-1].split("_")[0])[:80]
                    if not base.startswith("/") or not key:
                        continue
                    if mkt == "zh-CN" and not first:
                        first = key
                    got.append({"key": key, "base": base, "title": im.get("title", ""), "copyright": im.get("copyright", ""),
                                "date": im.get("startdate", ""), "link": im.get("copyrightlink", "")})
        if not got:
            return
        with _bg_lock:
            idx_d = _bg_load()
            have = {it["key"] for it in idx_d["items"]}
            for it in got:
                if it["key"] not in have:
                    have.add(it["key"])
                    idx_d["items"].append(it)
            idx_d["items"].sort(key=lambda it: (it.get("date", ""), it["key"] == first), reverse=True)
            idx_d["first"] = first
            idx_d["date"] = _bg_today()
            _bg_save(idx_d)
            items = list(idx_d["items"])
        for it in items[:BG_KEEP]:
            for z in BG_SIZES:
                fp = _bg_file(it["key"], z)
                old = os.path.getsize(fp) if os.path.isfile(fp) else 0
                if old and (old <= BG_LITE_MAX or not it.get("base")):
                    continue
                try:
                    url = "https://www.bing.com" + it["base"] + "_" + z + ".jpg"
                    if BG_QLT.get(z):
                        url += "&qlt=%d" % BG_QLT[z]
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    r = urllib.request.urlopen(req, timeout=20)
                    blob = r.read(8 * 1024 * 1024)
                    if not (r.headers.get("Content-Type", "").startswith("image/") and len(blob) > 10000):
                        continue
                    if old and len(blob) >= old:      # 压缩版反而不小：留着旧的
                        continue
                    with open(fp + ".tmp", "wb") as f:
                        f.write(blob)
                    os.replace(fp + ".tmp", fp)
                except Exception:
                    pass
                time.sleep(0.3)
        with _bg_lock:
            idx_d = _bg_load()
            idx_d["lite"] = BG_LITE_VER
            _bg_save(idx_d)
            if len(idx_d["items"]) > BG_KEEP:
                for it in idx_d["items"][BG_KEEP:]:
                    for z in BG_SIZES:
                        try:
                            os.remove(_bg_file(it["key"], z))
                        except Exception:
                            pass
                idx_d["items"] = idx_d["items"][:BG_KEEP]
                _bg_save(idx_d)
    finally:
        _bg_state["running"] = False

def _bg_kick():
    """图库不是今天的就在后台更新一次；失败 30 分钟后再试。不阻塞出页。"""
    d = _bg_load()
    if (d.get("date") == _bg_today() and d.get("lite") == BG_LITE_VER) or _bg_state["running"] or time.time() - _bg_state["tried"] < 1800:
        return
    _bg_state["running"] = True
    _bg_state["tried"] = time.time()
    threading.Thread(target=_bg_refresh, daemon=True, name="bg-refresh").start()

def get_bing_list():
    """返回壁纸列表 [{url,title,copyright}]，今天的在前。已下载到本地的用 /bgimg/ 地址，其余不返回。"""
    _bg_kick()
    out = []
    for it in _bg_load()["items"][:BG_KEEP]:
        if _bg_have(it["key"]):
            out.append({"url": "/bgimg/%s_1920x1080.jpg" % it["key"], "title": it.get("title", ""), "copyright": it.get("copyright", "")})
    if out:
        return out
    try:  # 图库还没下好：用旧缓存（Bing 原地址）
        with open(BG_CACHE_FILE, encoding="utf-8") as f:
            cached = json.load(f)
        return [{"url": m["url"], "title": m.get("title", ""), "copyright": m.get("copyright", "")} for m in cached.get("images") or [] if m.get("url")]
    except Exception:
        return []


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.remote import cached
