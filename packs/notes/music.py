"""随手记配乐：经服务端代理把 Navidrome 的一首歌给公开页播放。

- 只认文章里存的那一首（song.id），公开页按分享 token 找到文章再找歌，访客碰不到别的曲目。
- Navidrome 地址、账号、Subsonic 令牌只在服务器里（wbcore.player 生成请求地址），响应里不回传任何上游头以外的东西，
  出错也不把地址/异常回给浏览器。
- 支持 Range（拖动进度）；Navidrome 没配置或连不上时 available() 为 False，公开页就不放播放器。
"""
import re
import threading
import time
import urllib.error
import urllib.request

_urlopen = urllib.request.urlopen   # 测试替换成假的
OK_TTL, BAD_TTL = 300, 60
_cache = {}
_lock = threading.Lock()


def configured():
    try:
        return bool(player.navidrome_config())
    except Exception:
        return False


def _other_source(song_id):
    """带别的音源前缀的 id（如 ne3f9a2c:123）：配乐目前只支持旧 nd 源（Navidrome），别的源当作放不了。"""
    from wbcore import music
    pre, sep, _ = str(song_id).partition(":")
    return bool(sep and music.SID_RE.fullmatch(pre))


def available(song_id, timeout=4):
    """这首歌现在能不能放（Navidrome 配好、连得上、歌还在）。结果缓存：好 5 分钟、坏 1 分钟。"""
    if not song_id or not configured() or _other_source(song_id):
        return False
    now = time.time()
    with _lock:
        hit = _cache.get(song_id)
        if hit and now - hit[1] < (OK_TTL if hit[0] else BAD_TTL):
            return hit[0]
    ok = False
    try:
        url = player.navidrome_api_url("getSong", {"id": song_id})
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        with _urlopen(req, timeout=timeout) as r:
            raw = r.read(256 * 1024)
        import json
        root = (json.loads(raw.decode("utf-8")) or {}).get("subsonic-response") or {}
        ok = root.get("status") == "ok" and isinstance(root.get("song"), dict)
    except Exception:
        ok = False
    with _lock:
        _cache[song_id] = (ok, now)
        if len(_cache) > 500:
            _cache.clear()
    return ok


def forget(song_id=None):
    with _lock:
        if song_id:
            _cache.pop(song_id, None)
        else:
            _cache.clear()


def _bad(h, code, msg):
    body = msg.encode("utf-8")
    h.send_response(code)
    h.send_header("Content-Type", "text/plain; charset=utf-8")
    h.send_header("Content-Length", str(len(body)))
    h.send_header("Cache-Control", "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("X-Robots-Tag", "noindex, nofollow")
    h.end_headers()
    h.wfile.write(body)


def stream(h, song_id):
    """把这首歌的音频流转给浏览器，透传 Range。"""
    if not configured() or _other_source(song_id):
        _bad(h, 404, "没有配乐")
        return
    rng = h.headers.get("Range", "")
    headers = {"User-Agent": UA, "Accept": "audio/*,application/octet-stream;q=0.9,*/*;q=0.5"}
    if rng:
        if not re.fullmatch(r"bytes=\d{0,15}-\d{0,15}", rng) or rng == "bytes=-":
            h.send_response(416)
            h.send_header("Content-Length", "0")
            h.send_header("Accept-Ranges", "bytes")
            h.end_headers()
            return
        headers["Range"] = rng
    try:
        req = urllib.request.Request(player.navidrome_api_url("stream", {"id": song_id}), headers=headers)
        with _urlopen(req, timeout=30) as r:
            ctype = r.headers.get("Content-Type") or "audio/mpeg"
            if not (ctype.startswith("audio/") or ctype.startswith("application/octet-stream") or ctype.startswith("video/")):
                _bad(h, 502, "音频不可用")
                return
            h.send_response(getattr(r, "status", 200) or 200)
            h.send_header("Content-Type", ctype.split(";")[0].strip() if ctype.startswith("application/") else ctype)
            for k in ("Content-Length", "Content-Range", "ETag", "Last-Modified"):
                v = r.headers.get(k)
                if v:
                    h.send_header(k, v)
            h.send_header("Accept-Ranges", "bytes")
            h.send_header("Cache-Control", "private, no-store")
            h.send_header("X-Content-Type-Options", "nosniff")
            h.send_header("X-Robots-Tag", "noindex, nofollow")
            h.send_header("Content-Disposition", "inline")
            h.end_headers()
            try:
                while True:
                    chunk = r.read(64 * 1024)
                    if not chunk:
                        break
                    h.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                h.close_connection = True
    except urllib.error.HTTPError as e:
        if e.code == 416:
            h.send_response(416)
            cr = e.headers.get("Content-Range") if e.headers else None
            if cr and re.fullmatch(r"bytes \*/\d{1,15}", cr):
                h.send_header("Content-Range", cr)
            h.send_header("Accept-Ranges", "bytes")
            h.send_header("Content-Length", "0")
            h.end_headers()
        else:
            forget(song_id)
            _bad(h, 502, "音频暂时放不了")
    except Exception:
        forget(song_id)
        _bad(h, 502, "音频暂时放不了")


def cover(h, cover_id):
    if not cover_id or not configured() or _other_source(cover_id):
        _bad(h, 404, "没有封面")
        return
    try:
        req = urllib.request.Request(player.navidrome_api_url("getCoverArt", {"id": cover_id, "size": "512"}),
                                     headers={"User-Agent": UA, "Accept": "image/*"})
        with _urlopen(req, timeout=15) as r:
            blob = r.read(4 * 1024 * 1024 + 1)
            mime = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if len(blob) > 4 * 1024 * 1024 or mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            _bad(h, 502, "封面不可用")
            return
        h.send_response(200)
        h.send_header("Content-Type", mime)
        h.send_header("Content-Length", str(len(blob)))
        h.send_header("Cache-Control", "private, max-age=3600")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        h.end_headers()
        h.wfile.write(blob)
    except Exception:
        _bad(h, 502, "封面不可用")


from wbcore import player  # noqa: E402
from wbcore.config import UA  # noqa: E402
