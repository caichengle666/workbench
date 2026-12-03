"""音乐源的内核能力（2026-11-29）：music.search / music.playlists / music.recent / music.now_playing，全部只读。
写操作（切源、收藏、播放控制）暂不开放。Agent 看到的是当前激活的源；曲目 id 和播放器里一样带源前缀。"""
from wbcore.music import MusicError


def _act():
    from wbcore import music
    src = music.active()
    if not src:
        raise ValueError("播放器还没配置音乐源")
    return music, src


def _brief(t):
    return {k: t.get(k) for k in ("id", "title", "artist", "album", "duration")}


def cap_search(args, ctx):
    music, src = _act()
    q = str(args.get("q") or "").strip()
    limit = int(args.get("limit") or 20)
    try:
        if "search" not in src.caps():
            return 409, {"ok": False, "error": "not_supported", "msg": "当前音源不支持搜索"}
        tracks, _ = src.songs(q, 0, "default")
    except MusicError as e:
        return (e.status if e.status < 500 else 502), {"ok": False, "error": e.code, "msg": e.msg}
    tracks = music.tag_tracks(src, tracks)
    return {"ok": True, "source": src.name, "tracks": [_brief(t) for t in tracks[:limit]], "total": len(tracks)}


def cap_playlists(args, ctx):
    music, src = _act()
    pid = str(args.get("id") or "")
    try:
        caps = src.caps()
        if pid:
            s, raw = music.split(pid)
            if s.sid != src.sid:
                raise ValueError("只能看当前音源的歌单")
            rows = music.special_tracks(s, raw)
            if rows is None:
                rows = s.playlist_tracks(raw)
            rows = music.tag_tracks(s, rows)
            limit = int(args.get("limit") or 100)
            return {"ok": True, "source": src.name, "tracks": [_brief(t) for t in rows[:limit]], "total": len(rows)}
        lists = [dict(p, id=music.prefix(src.sid, p["id"])) for p in src.playlists()] if "playlists" in caps else []
        if "liked" in caps:
            lists.insert(0, {"id": music.prefix(src.sid, "_liked"), "name": "我喜欢", "songCount": None})
        if "daily" in caps:
            lists.insert(1 if "liked" in caps else 0, {"id": music.prefix(src.sid, "_daily"), "name": "每日推荐", "songCount": None})
    except MusicError as e:
        return (e.status if e.status < 500 else 502), {"ok": False, "error": e.code, "msg": e.msg}
    return {"ok": True, "source": src.name, "playlists": lists}


def cap_recent(args, ctx):
    music, src = _act()
    limit = int(args.get("limit") or 20)
    try:
        if "recent" not in src.caps():
            return 409, {"ok": False, "error": "not_supported", "msg": "当前音源不支持最近播放"}
        rows = music.tag_tracks(src, src.recent())
    except MusicError as e:
        return (e.status if e.status < 500 else 502), {"ok": False, "error": e.code, "msg": e.msg}
    return {"ok": True, "source": src.name, "tracks": [_brief(t) for t in rows[:limit]], "total": len(rows)}


def cap_now_playing(args, ctx):
    from wbcore import playerstate
    st = playerstate.load()
    if not st:
        return {"ok": True, "state": None}
    return {"ok": True, "state": {"song": _brief(st["song"]), "position": st["position"], "playing": st["playing"],
                                  "device": st["device"].get("name"), "updated": st["updated"],
                                  "queue_length": len(st.get("queue") or [])}}


from wbcore.plugins import capabilities as _caps  # noqa: E402

_caps.register("music.search", cap_search, _caps.CORE, label="音乐播放器", timeout=20,
               desc="在当前音乐源里搜歌（歌名/歌手），返回曲目 id、歌名、歌手、专辑、时长；只读",
               schema={"q": {"type": "string", "required": True, "max": 120, "desc": "关键词"},
                       "limit": {"type": "integer", "min": 1, "max": 100, "desc": "最多返回几首，默认 20"}})
_caps.register("music.playlists", cap_playlists, _caps.CORE, label="音乐播放器", timeout=30,
               desc="不带 id：列出当前音乐源的歌单（含「我喜欢」「每日推荐」，看音源支持）；带 id：列出那个歌单里的歌；只读",
               schema={"id": {"type": "string", "max": 200, "desc": "歌单 id，可省"},
                       "limit": {"type": "integer", "min": 1, "max": 500, "desc": "带 id 时最多返回几首，默认 100"}})
_caps.register("music.recent", cap_recent, _caps.CORE, label="音乐播放器", timeout=30,
               desc="当前音乐源账号的「最近播放」歌曲（新的在前，最多 100 首；网易云要先扫码登录，Subsonic 只有 Navidrome 支持）；只读",
               schema={"limit": {"type": "integer", "min": 1, "max": 100, "desc": "最多返回几首，默认 20"}})
_caps.register("music.now_playing", cap_now_playing, _caps.CORE, label="音乐播放器",
               desc="读播放器续播记录：正在/最近放的歌、进度、是否在放、哪台设备；只读")

