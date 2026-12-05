"""Navidrome（Subsonic API）播放器后端。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from urllib.parse import urlparse, parse_qs

from wbcore.config import STATE_DIR
from wbcore.music import subsonic as _subsonic


# ---- Navidrome（Subsonic API）----
# 凭据仅保存在同目录 navidrome.json（权限 0600，已加入 .gitignore），密码绝不进入浏览器。
# 设置页开了「直连播放」（navidrome.json 的 direct=true）时，登录后的浏览器会拿到一次性加盐的 Subsonic 令牌
# （md5(密码+salt)），音频和封面直接从 Navidrome 拉，不经工作台服务器中转；默认关闭 = 全部走同源代理。
# API Key（2026-12-05）：navidrome.json 可以多一个 apiKey 键（Navidrome 0.65+ 的 OpenSubsonic apiKeyAuthentication），
# 用户名 + 密码变成可选：填了账号密码就全部用账号密码（Key 不用）；只有没填账号密码时 Subsonic 请求和直连播放才用 Key
# （此时没有排序 / 最近播放，原生 API 只认账号密码）。没有 apiKey 的旧文件行为不变；
# 回滚到旧版本时，文件里有用户名密码就照常能用（旧版本不认识 apiKey，忽略它）。Key 不回传浏览器，info 只给 has_api_key。
NAVIDROME_FILE = os.path.join(STATE_DIR, "navidrome.json")
NAVIDROME_API_VERSION = "1.16.1"


def navidrome_config():
    try:
        with open(NAVIDROME_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        base = str(cfg.get("url") or "").strip().rstrip("/")
        user = str(cfg.get("username") or "").strip()
        password = str(cfg.get("password") or "")
        key = str(cfg.get("apiKey") or "").strip()
        parsed = urlparse(base)
        if (parsed.scheme != "https" or not parsed.netloc or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment or parsed.username or parsed.password
                or not (key or (user and password))):
            return None
        out = {"url": base}
        if key:
            out["apiKey"] = key
        if user and password:
            out.update(username=user, password=password)
        return out
    except Exception:
        return None


def navidrome_api_url(endpoint, params=None):
    """旧 nd 源（navidrome.json）的 Subsonic 请求地址；实现在 wbcore/music/subsonic.py。"""
    return _subsonic.api_url(navidrome_config(), endpoint, params)


def navidrome_json(endpoint, params=None, timeout=18):
    return _subsonic.json_call(navidrome_config(), endpoint, params, timeout)


def _navidrome_url_ok(base):
    parsed = urlparse(base)
    return (parsed.scheme == "https" and bool(parsed.netloc) and parsed.path in ("", "/")
            and not parsed.query and not parsed.fragment and not parsed.username and not parsed.password)


def navidrome_settings_info():
    """设置页展示用：不回传密码。"""
    try:
        with open(NAVIDROME_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    return {"url": str(cfg.get("url") or ""), "username": str(cfg.get("username") or ""),
            "has_password": bool(cfg.get("password")), "has_api_key": bool(cfg.get("apiKey")),
            "ok": navidrome_config() is not None,
            "direct": bool(cfg.get("direct")),
            "updated": int(os.path.getmtime(NAVIDROME_FILE)) if os.path.exists(NAVIDROME_FILE) else 0}


def navidrome_settings_save(url, username, password, api_key=None):
    """保存 navidrome.json（0600）。密码、API Key 留空（或 None）= 沿用原值；用户名清空 = 不再用密码（一并清掉）。
    认证至少一套：API Key，或 用户名 + 密码（校验和新 Subsonic 源共用 subsonic.check_auth）。"""
    url = str(url or "").strip().rstrip("/")
    username = str(username or "").strip()
    password = str(password or "")
    api_key = str(api_key or "").strip()
    if not url and not username and not password and not api_key:
        if os.path.exists(NAVIDROME_FILE):
            os.remove(NAVIDROME_FILE)
        _subsonic.forget()
        return
    if len(url) > 300 or not _navidrome_url_ok(url):
        raise ValueError("地址要是 https://域名 这种根地址，不带路径")
    if len(username) > 100 or any(c in username for c in "\r\n"):
        raise ValueError("用户名不对")
    if len(password) > 300 or any(c in password for c in "\r\n"):
        raise ValueError("密码格式不对")
    try:
        with open(NAVIDROME_FILE, encoding="utf-8") as f:
            old = json.load(f) or {}
        if not isinstance(old, dict):
            old = {}
    except Exception:
        old = {}
    if not password:
        password = str(old.get("password") or "")
    if not api_key:
        api_key = str(old.get("apiKey") or "")
    cfg = _subsonic.check_auth({"url": url, "username": username, "password": password, "apiKey": api_key})
    out = {"url": url, "username": username, "password": cfg["password"], "direct": bool(old.get("direct"))}
    if api_key:
        out["apiKey"] = api_key        # 只增这一个键；没 Key 时文件和旧格式完全一样
    _write_private(NAVIDROME_FILE, out)
    _subsonic.forget()


def navidrome_set_direct(on):
    """切换直连播放；只改 direct 字段，其他原样保留。"""
    try:
        with open(NAVIDROME_FILE, encoding="utf-8") as f:
            cfg = json.load(f) or {}
    except Exception:
        cfg = {}
    if not cfg.get("url"):
        raise ValueError("先填好 Navidrome 地址和账号")
    cfg["direct"] = bool(on)
    _write_private(NAVIDROME_FILE, cfg)


def navidrome_direct_info():
    """给播放器：直连开着就给根地址 + 认证查询串（跟随实际用的那套：有账号密码给一次性加盐令牌，只有 Key 给 Key；都不含密码）。"""
    cfg = navidrome_config()
    if not cfg:
        return {"direct": False}
    try:
        with open(NAVIDROME_FILE, encoding="utf-8") as f:
            on = bool((json.load(f) or {}).get("direct"))
    except Exception:
        on = False
    if not on:
        return {"direct": False}
    q = urllib.parse.urlencode(_subsonic.auth_params(cfg))
    return {"direct": True, "base": cfg["url"], "q": q}


def navidrome_settings_test():
    if not navidrome_config():
        return {"ok": False, "msg": "还没填完整"}
    t0 = time.time()
    data, err = navidrome_json("ping", timeout=12)
    if err:
        # Subsonic 认证失败时 status=failed，这里不区分细节，避免回传凭据相关信息
        return {"ok": False, "msg": "连不上或 API Key 无效（需要 Navidrome 0.65+）" if _subsonic.uses_key(navidrome_config())
                else "连不上或账号密码不对"}
    return {"ok": True, "msg": "连接正常（%.1f 秒）" % (time.time() - t0)}


def navidrome_sorted_songs(query, offset, sort):
    """Use Navidrome's native API for global date-added sorting, not per-page sorting."""
    return _subsonic.native_sorted(navidrome_config(), query, offset, sort)


def navidrome_id(value):
    value = str(value or "")
    return value if len(value) <= 256 and re.fullmatch(r"[A-Za-z0-9_.:-]+", value) else ""


def navidrome_items(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def player_track(item):
    """Convert a Navidrome song entry to the stable player track shape."""
    if not isinstance(item, dict):
        return None
    sid = navidrome_id(item.get("id"))
    if not sid:
        return None
    try:
        duration = max(0, int(item.get("duration") or 0))
    except (TypeError, ValueError):
        duration = 0
    return {"id": sid, "title": str(item.get("title") or "未命名曲目")[:240],
            "artist": str(item.get("artist") or "")[:160],
            "album": str(item.get("album") or "")[:200],
            "coverArt": navidrome_id(item.get("coverArt")),
            "duration": duration}


def _lyrics_text(value):
    if isinstance(value, dict):
        value = value.get("text")
    return str(value or "").replace("\r", "").replace("\n", " ").strip()[:2000]


def player_lyrics_text(data):
    """Return bounded APlayer LRC; never invent sync timing for plain text."""
    root = data if isinstance(data, dict) else {}
    candidates = root.get("structuredLyrics")
    if candidates is None:
        listing = root.get("lyricsList")
        if isinstance(listing, dict):
            candidates = listing.get("structuredLyrics")
    if candidates is None:
        lyr = root.get("lyrics")
        if isinstance(lyr, dict):
            candidates = lyr.get("structuredLyrics")
        elif isinstance(lyr, list):
            for entry in lyr:
                if isinstance(entry, dict) and entry.get("structuredLyrics") is not None:
                    candidates = entry.get("structuredLyrics")
                    break
    if isinstance(candidates, dict):
        candidates = [candidates]
    synced = []
    plain = []
    for block in candidates or []:
        if not isinstance(block, dict):
            continue
        lines = block.get("line") or block.get("lines") or []
        if isinstance(lines, dict):
            lines = [lines]
        for line in lines:
            if not isinstance(line, dict):
                continue
            text = _lyrics_text(line.get("value") if "value" in line else line.get("text"))
            if not text:
                continue
            raw_start = line.get("start")
            try:
                start = float(raw_start)
                if not math.isfinite(start) or start < 0:
                    raise ValueError
                # Navidrome structuredLyrics uses milliseconds; reject absurd values.
                seconds = start / 1000.0
                if seconds > 99 * 60 + 59.999:
                    raise ValueError
                minutes = min(99, int(seconds // 60))
                remainder = min(59.999, seconds - minutes * 60)
                synced.append((seconds, f"[{minutes:02d}:{remainder:06.3f}]" + text))
            except (TypeError, ValueError, OverflowError):
                plain.append(text)
    if synced:
        synced.sort(key=lambda x: x[0])
        return "\n".join(line for _, line in synced)[:256 * 1024]
    if plain:
        return "[00:00.00]" + " ".join(plain)[:256 * 1024 - 11]
    # Some Navidrome versions expose an unsynchronised text field alongside structuredLyrics.
    raw = root.get("text") or root.get("lyricsText")
    text = _lyrics_text(raw)
    return ("[00:00.00]" + text)[:256 * 1024] if text else "[00:00.00]暂无歌词"


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.auth import _write_private
from wbcore.config import UA
