"""Jellyfin / Emby 音乐源（2026-11-29）。

认证二选一：API Key（管理后台「API 密钥」生成；配用户名就用那个用户，不配用第一个用户）或用户名 + 密码
（POST /Users/AuthenticateByName 换 AccessToken，只放内存，401 时重登一次）。令牌只在服务端请求头里
（Authorization: MediaBrowser … Token="…" + X-Emby-Token），从不进前端 URL，所以不支持直连播放。
播放走 /Audio/{id}/universal：转码可选（不转 / mp3 320k / mp3 192k / aac 256k）。歌词用 Jellyfin 10.9+ 的
/Audio/{id}/Lyrics，Emby 或没有歌词时显示「暂无歌词」。
最近播放：/Users/{uid}/Items?IncludeItemTypes=Audio&Filters=IsPlayed&SortBy=DatePlayed&SortOrder=Descending&Limit=100
（播放记录是 Jellyfin 按用户记的：API Key 模式就是配置里那个用户 / 第一个用户的记录）。
"""
import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from wbcore.music import net
from wbcore.music.base import RECENT_LIMIT, MusicError, MusicSource, Stream, track
from wbcore.music.subsonic import check_url as _check_url

_UA = "Mozilla/5.0 workbench"
_tok_lock = threading.Lock()
_tokens = {}      # sid -> {"key", "token", "uid"}
TRANSCODE = {"": None, "mp3_320": ("mp3", "mp3", 320000), "mp3_192": ("mp3", "mp3", 192000), "aac_256": ("aac", "ts", 256000)}


def _cfgkey(cfg):
    return hashlib.sha256(json.dumps([cfg.get(k) for k in ("url", "api_key", "username", "password")]).encode()).hexdigest()


class JellyfinSource(MusicSource):
    type = "jellyfin"
    label = "Jellyfin / Emby（API Key 或用户名密码）"
    FIELDS = (
        {"key": "url", "label": "地址", "kind": "url", "required": True, "placeholder": "https://jellyfin.example.com"},
        {"key": "api_key", "label": "API Key", "kind": "password", "secret": True, "placeholder": "和密码二选一"},
        {"key": "username", "label": "用户名", "kind": "text", "placeholder": "API Key 模式可不填（用第一个用户）"},
        {"key": "password", "label": "密码", "kind": "password", "secret": True},
        {"key": "transcode", "label": "转码", "kind": "select",
         "options": [["", "不转码（原始格式）"], ["mp3_320", "mp3 320k"], ["mp3_192", "mp3 192k（省流量）"], ["aac_256", "aac 256k"]]},
    )
    check_url = staticmethod(_check_url)

    @staticmethod
    def validate(cfg):
        if cfg.get("url") and not cfg.get("api_key") and not (cfg.get("username") and cfg.get("password")):
            raise ValueError("填 API Key，或者用户名 + 密码")

    @staticmethod
    def forget(sid):
        with _tok_lock:
            _tokens.pop(sid, None)

    def configured(self):
        c = self.cfg
        return bool(c.get("url") and (c.get("api_key") or (c.get("username") and c.get("password"))))

    def caps(self):
        return {"playlists", "songs", "search", "sort", "lyrics", "cover", "liked", "recent"}

    def _policy(self):
        return net.Policy(trusted=[self.cfg.get("url")])

    def _auth_header(self, token):
        v = 'MediaBrowser Client="workbench", Device="workbench", DeviceId="wbp-%s", Version="1.0"' % self.sid
        if token:
            v += ', Token="%s"' % token
        h = {"Authorization": v, "X-Emby-Authorization": v}
        if token:
            h["X-Emby-Token"] = token
        return h

    def _raw(self, method, path, params=None, body=None, token=None, timeout=18):
        url = self.cfg["url"] + path + ("?" + urllib.parse.urlencode(params) if params else "")
        headers = dict({"User-Agent": _UA, "Accept": "application/json"}, **self._auth_header(token))
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with net.open(req, timeout, self._policy()) as resp:
            return net.read_json(resp) if resp.status != 204 else {}

    def _login(self, force=False):
        """-> (token, uid)。"""
        if not self.configured():
            raise MusicError("not_configured", "还没填完整", 400)
        key = _cfgkey(self.cfg)
        with _tok_lock:
            st = _tokens.get(self.sid)
            if st and st["key"] == key and not force:
                return st["token"], st["uid"]
        try:
            if self.cfg.get("api_key"):
                token = self.cfg["api_key"]
                users = self._raw("GET", "/Users", token=token)
                if not isinstance(users, list) or not users:
                    raise MusicError("auth", "API Key 不对或没有用户")
                want = (self.cfg.get("username") or "").lower()
                u = next((x for x in users if want and str(x.get("Name") or "").lower() == want), None) or users[0]
                uid = str(u.get("Id") or "")
            else:
                r = self._raw("POST", "/Users/AuthenticateByName",
                              body={"Username": self.cfg["username"], "Pw": self.cfg["password"]})
                token = str(r.get("AccessToken") or "")
                uid = str((r.get("User") or {}).get("Id") or "")
            if not token or not uid:
                raise MusicError("auth", "账号密码或 API Key 不对")
        except urllib.error.HTTPError as e:
            raise MusicError("auth" if e.code in (400, 401, 403) else "upstream",
                             "账号密码或 API Key 不对" if e.code in (400, 401, 403) else "连不上 Jellyfin")
        except MusicError:
            raise
        except Exception:
            raise MusicError("upstream", "连不上 Jellyfin")
        with _tok_lock:
            _tokens[self.sid] = {"key": key, "token": token, "uid": uid}
        return token, uid

    def _get(self, path, params=None, timeout=18):
        for attempt in range(2):
            token, uid = self._login(force=attempt > 0)
            try:
                return self._raw("GET", path.replace("{uid}", uid), params, token=token, timeout=timeout), uid
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0 and not self.cfg.get("api_key"):
                    continue
                raise MusicError("auth" if e.code == 401 else "upstream", "Jellyfin 读取失败")
            except net.Blocked:
                raise MusicError("blocked", "地址不允许")
            except Exception:
                raise MusicError("upstream", "Jellyfin 读取失败")
        raise MusicError("upstream", "Jellyfin 读取失败")

    def ping(self):
        t0 = time.time()
        info, _ = self._get("/System/Info")
        name = str(info.get("ProductName") or "Jellyfin").replace(" Server", "")[:30]
        return "连接正常（%.1f 秒，%s %s）" % (time.time() - t0, name, str(info.get("Version") or "")[:20])

    def status(self):
        return {}

    @staticmethod
    def _track(it):
        if not isinstance(it, dict) or (it.get("Type") and it.get("Type") != "Audio"):
            return None
        cover = it.get("Id") if (it.get("ImageTags") or {}).get("Primary") else (
            it.get("AlbumId") if it.get("AlbumPrimaryImageTag") else "")
        artists = it.get("Artists") or []
        artist = " / ".join(str(a) for a in artists[:4]) if artists else it.get("AlbumArtist")
        return track(it.get("Id"), it.get("Name"), artist, it.get("Album"), cover or "",
                     (it.get("RunTimeTicks") or 0) / 10000000.0)

    def _items(self, params):
        base = {"Recursive": "true", "Fields": "DateCreated,ChildCount", "EnableImageTypes": "Primary"}
        base.update(params)
        data, _ = self._get("/Users/{uid}/Items", base)
        return data.get("Items") or [], data.get("TotalRecordCount")

    def playlists(self):
        items, _ = self._items({"IncludeItemTypes": "Playlist"})
        out = []
        for it in items:
            if isinstance(it, dict) and it.get("Id") and (it.get("MediaType") in (None, "", "Audio")):
                out.append({"id": str(it["Id"]), "name": str(it.get("Name") or "未命名歌单")[:160],
                            "songCount": int(it.get("ChildCount") or 0)})
        return out

    def playlist_tracks(self, pid):
        items, _ = self._items({"ParentId": pid, "Recursive": "false"})
        return [t for t in (self._track(i) for i in items) if t]

    def liked(self):
        items, _ = self._items({"IncludeItemTypes": "Audio", "Filters": "IsFavorite", "SortBy": "SortName", "Limit": "500"})
        return [t for t in (self._track(i) for i in items) if t]

    def recent(self):
        """最近播放：当前用户放过的歌（Filters=IsPlayed），按最后播放时间（DatePlayed）倒序。"""
        items, _ = self._items({"IncludeItemTypes": "Audio", "Filters": "IsPlayed", "SortBy": "DatePlayed",
                                "SortOrder": "Descending", "Limit": str(RECENT_LIMIT)})
        return [t for t in (self._track(i) for i in items) if t][:RECENT_LIMIT]

    def songs(self, query, offset, sort):
        p = {"IncludeItemTypes": "Audio", "StartIndex": str(offset), "Limit": "100"}
        if sort in ("newest", "oldest"):
            p.update(SortBy="DateCreated,SortName", SortOrder="Descending" if sort == "newest" else "Ascending")
        else:
            p.update(SortBy="AlbumArtist,Album,SortName", SortOrder="Ascending")
        if query:
            p["SearchTerm"] = query
        items, total = self._items(p)
        out = [t for t in (self._track(i) for i in items) if t]
        more = offset + len(items) < int(total) if isinstance(total, int) else len(items) == 100
        return out, more

    def lyrics(self, tid):
        from wbcore.player import player_lyrics_text
        try:
            data, _ = self._get("/Audio/%s/Lyrics" % urllib.parse.quote(tid, safe=""))
        except MusicError:
            return "[00:00.00]暂无歌词"
        lines = []
        for ln in data.get("Lyrics") or []:
            if not isinstance(ln, dict):
                continue
            start = ln.get("Start")
            lines.append({"value": ln.get("Text") or "", "start": start / 10000.0 if isinstance(start, (int, float)) else None})
        return player_lyrics_text({"structuredLyrics": [{"line": lines}]})

    def stream(self, tid):
        token, uid = self._login()
        p = {"UserId": uid, "DeviceId": "wbp-" + self.sid, "Container": "opus,webm|opus,mp3,aac,m4a|aac,m4b|aac,flac,webma,webm|webma,wav,ogg"}
        tc = TRANSCODE.get(self.cfg.get("transcode") or "")
        if tc:
            p.update(AudioCodec=tc[0], TranscodingContainer=tc[1], TranscodingProtocol="http",
                     MaxStreamingBitrate=str(tc[2]), Container=tc[0])
        else:
            p["MaxStreamingBitrate"] = "140000000"
        url = self.cfg["url"] + "/Audio/%s/universal?%s" % (urllib.parse.quote(tid, safe=""), urllib.parse.urlencode(p))
        return Stream(url, headers=self._auth_header(token), policy=self._policy())

    def cover(self, cid):
        token, _ = self._login()
        url = self.cfg["url"] + "/Items/%s/Images/Primary?maxHeight=256&quality=85" % urllib.parse.quote(cid, safe="")
        return Stream(url, headers=self._auth_header(token), policy=self._policy())
