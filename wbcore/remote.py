"""远程数据通用缓存（内存 + 磁盘兜底）。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math


# ---- 远程数据：通用缓存（内存 + 磁盘兜底；失败时保留上次的好数据）----
_CACHE = {}
_cache_lock = threading.Lock()


def _http_json(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def cached(key, ttl, fetch, force=False):
    """返回 {"ok", "at", "data", "err"}。只读缓存时不阻塞：后台线程负责刷新。"""
    with _cache_lock:
        c = _CACHE.get(key)
    if c is None:
        try:
            with open(os.path.join(CACHE_DIR, key + ".json"), encoding="utf-8") as f:
                c = json.load(f)
        except Exception:
            c = None
    if c and not force and time.time() - c.get("at", 0) < ttl:
        return c
    try:
        data = fetch()
        c = {"ok": True, "at": time.time(), "data": data, "err": ""}
        try:
            with open(os.path.join(CACHE_DIR, key + ".json"), "w", encoding="utf-8") as f:
                json.dump(c, f, ensure_ascii=False)
        except Exception:
            pass
    except Exception as e:
        msg = str(e)[:200]
        if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
            msg = "密钥没填或无效，去「插件」页里对应插件的设置填写"
        if c:
            c = dict(c, err=msg)
        else:
            c = {"ok": False, "at": 0, "data": None, "err": msg}
    with _cache_lock:
        _CACHE[key] = c
    return c


def _load(key):
    """内存或磁盘里的缓存；都没有返回 None（和 peek 的区别：peek 会给占位）。"""
    with _cache_lock:
        c = _CACHE.get(key)
    if c is None:
        try:
            with open(os.path.join(CACHE_DIR, key + ".json"), encoding="utf-8") as f:
                c = json.load(f)
        except Exception:
            c = None
    return c


_SWR_LOCK = threading.Lock()
_SWR_INFLIGHT = {}     # key -> threading.Event（这个 key 正在后台刷新）
_SWR_LAST_TRY = {}     # key -> 上次开始后台刷新的时间
SWR_RETRY_GAP = 10     # 上游一直失败时，同一个 key 至少隔这么多秒才再试


def _swr_kick(key, ttl, fetch):
    """后台刷新一个 key；同一个 key 同时只跑一个。返回 (Event, 这次是否新起了刷新)，Event 刷完 set。"""
    with _SWR_LOCK:
        ev = _SWR_INFLIGHT.get(key)
        if ev is not None:
            return ev, False
        ev = threading.Event()
        if time.time() - _SWR_LAST_TRY.get(key, 0) < SWR_RETRY_GAP:
            ev.set()          # 刚试过（多半失败了），这次不再打上游
            return ev, False
        _SWR_LAST_TRY[key] = time.time()
        _SWR_INFLIGHT[key] = ev

    def run():
        try:
            cached(key, ttl, fetch)
        except Exception:
            pass
        finally:
            with _SWR_LOCK:
                _SWR_INFLIGHT.pop(key, None)
            ev.set()
    threading.Thread(target=run, daemon=True, name="swr-" + key).start()
    return ev, True


def swr(key, ttl, fetch, wait=0.0):
    """stale-while-revalidate（2026-11-29，给请求路径用）：有缓存就立即返回（再旧也先给），
    过期了在后台刷新（同一个 key 只刷一个，失败后至少隔 SWR_RETRY_GAP 秒再试）；
    一份缓存都没有、且这次新起了刷新时最多等 wait 秒（别的请求已在刷 / 刚失败过就不等），等不到给 peek 同样的占位。返回结构和 cached() 一样。
    后台线程里的定时刷新照旧用 cached()（要等结果）。"""
    c = _load(key)
    if c is not None and time.time() - c.get("at", 0) < ttl:
        return c
    ev, started = _swr_kick(key, ttl, fetch)
    if started and (c is None or not c.get("data")) and wait > 0:
        ev.wait(wait)
        c = _load(key) or c
    return c if c is not None else {"ok": False, "at": 0, "data": None, "err": "还没取到数据"}


def peek(key):
    """只看缓存，不发请求（页面渲染用，保证不卡）。"""
    with _cache_lock:
        c = _CACHE.get(key)
    if c is None:
        try:
            with open(os.path.join(CACHE_DIR, key + ".json"), encoding="utf-8") as f:
                c = json.load(f)
        except Exception:
            c = {"ok": False, "at": 0, "data": None, "err": "还没取到数据"}
    return c


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.config import CACHE_DIR, UA
