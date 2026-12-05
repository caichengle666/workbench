"""Subsonic 兼容源：Navidrome、Airsonic(-Advanced)、Gonic、Ampache（Subsonic 模式）（2026-11-29）。

由原 wbcore/player.py 的 Navidrome 代码改造：请求构造、认证、原生排序都按配置参数化；
旧的 navidrome.json 就是 id 为 "nd" 的 Subsonic 源（wbcore.music 负责接管，见那里的说明），
player.navidrome_* 仍是对它的薄包装（随手记配乐、老测试照用）。

认证：默认 token+salt（md5(password+salt)，Subsonic 1.13.0+）；服务端报 41（LDAP 等不支持 token）或 30
（协议版本不兼容）时自动降级为明文密码的 hex 编码（p=enc:…，v=1.12.0），降级结果按源缓存在内存里；
也可在配置里固定 auth=token|plain。全程不打印、不回传带认证参数的 URL。

API Key（2026-12-05，OpenSubsonic apiKeyAuthentication 扩展，Navidrome 0.65+）。优先级：填了用户名 + 密码就全部用账号密码
（Subsonic 照旧 token+salt / 降级明文，原生 API 照旧），Key 不用；只有没填账号密码、只填了 Key 时才用 Key（uses_key）。用 Key 时 Subsonic 请求只带
apiKey/v/c/f，按规范不能再带 u/p/t/s（服务端会报 43 冲突），也不走 41/30 降级；错误码 44 = Key 无效，和 40/41 一样归为 "auth"
（42 = 服务端不支持这种认证、43 = 认证方式冲突，也归 "auth"）。Key 可以在 Navidrome 里随时撤销，直连播放给浏览器的也是 Key 而不是
密码派生的 token。但 Navidrome 原生 API（/auth/login 拿 JWT、/api/song）不认 apiKey（v0.65.0 server/auth.go），
所以只用 Key 时没有「按添加时间排序」和「最近播放」（见 has_password / SubsonicSource.native_ok）。
"""
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from wbcore.music import net
from wbcore.music.base import RECENT_LIMIT, MusicError, MusicSource, Stream, track

API_VERSION = "1.16.1"
PLAIN_VERSION = "1.12.0"
CLIENT = "workbench"
_UA = "Mozilla/5.0 workbench"
_state_lock = threading.Lock()
_auth_mode = {}      # 源 key -> "token" | "plain"（自动降级的结果）
_server = {}         # 源 key -> {"type": navidrome|gonic|…, "version": "1.16.1", "at": 时间}
_native = {}         # 源 key -> {"token", "expires"}（Navidrome 原生 API）
_native_lock = threading.Lock()
AUTH_CODES = (40, 41, 42, 43, 44)   # 40/41 账号密码 / token 不支持；42/43/44 apiKey 不支持 / 认证冲突 / Key 无效


def _key(cfg):
    return hashlib.sha256(("%s\0%s\0%s\0%s" % (cfg.get("url"), cfg.get("username"), cfg.get("password"),
                                              cfg.get("apiKey") or "")).encode()).hexdigest()


def has_password(cfg):
    """有没有用户名 + 密码（Navidrome 原生 API 只认这个，不认 apiKey）。"""
    return bool(cfg and cfg.get("username") and cfg.get("password"))


def uses_key(cfg):
    """实际用不用 API Key：只有没填用户名 + 密码、只填了 Key 时才用（两套都填 = 用账号密码，Key 不用）。"""
    return bool(cfg and cfg.get("apiKey")) and not has_password(cfg)


def auth_params(cfg, mode=None):
    if uses_key(cfg):
        # OpenSubsonic apiKeyAuthentication：只发 apiKey，不能同时带 u/p/t/s；不存在 token/plain 之分
        return {"apiKey": cfg["apiKey"], "v": API_VERSION, "c": CLIENT}
    mode = mode or cfg.get("auth") or _auth_mode.get(_key(cfg)) or "token"
    if mode == "plain":
        return {"u": cfg["username"], "p": "enc:" + cfg["password"].encode("utf-8").hex(), "v": PLAIN_VERSION, "c": CLIENT}
    salt = secrets.token_hex(8)
    token = hashlib.md5((cfg["password"] + salt).encode("utf-8")).hexdigest()
    return {"u": cfg["username"], "t": token, "s": salt, "v": API_VERSION, "c": CLIENT}


def api_url(cfg, endpoint, params=None, mode=None):
    if not cfg:
        return ""
    query = auth_params(cfg, mode)
    query["f"] = "json"
    if params:
        query.update(params)
    return cfg["url"] + "/rest/" + endpoint + ".view?" + urllib.parse.urlencode(query)


def policy(cfg):
    return net.Policy(trusted=[cfg.get("url")] if cfg else [])


def _call(cfg, endpoint, params, timeout, mode):
    url = api_url(cfg, endpoint, params, mode)
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with net.open(req, timeout, policy(cfg)) as response:
        raw = response.read(3 * 1024 * 1024 + 1)
    if len(raw) > 3 * 1024 * 1024:
        return None, "too_large", None
    obj = json.loads(raw.decode("utf-8"))
    root = obj.get("subsonic-response") or {}
    if root.get("status") != "ok":
        err = root.get("error") or {}
        return root, "upstream", err.get("code")
    return root, None, None


def json_call(cfg, endpoint, params=None, timeout=18):
    """-> (subsonic-response 根, 错误码或 None)。和原 navidrome_json 同一返回约定。"""
    if not cfg:
        return None, "not_configured"
    try:
        root, err, code = _call(cfg, endpoint, params, timeout, None)
        k = _key(cfg)
        if err and code in (30, 41) and not uses_key(cfg) and not cfg.get("auth") and _auth_mode.get(k) != "plain":
            root2, err2, code2 = _call(cfg, endpoint, params, timeout, "plain")
            if not err2:
                with _state_lock:
                    _auth_mode[k] = "plain"
                root, err, code = root2, None, None
            else:
                root, err, code = root2, err2, code2
        if err:
            return None, ("auth" if code in AUTH_CODES else err)
        if root.get("type") or root.get("version"):
            with _state_lock:
                _server[k] = {"type": str(root.get("type") or "").lower()[:40],
                              "version": str(root.get("serverVersion") or root.get("version") or "")[:40],
                              "open": bool(root.get("openSubsonic")), "at": time.time()}
        return root, None
    except Exception:
        # 不把含认证查询参数的 URL 或底层异常回传、打印。
        return None, "upstream"


def server_info(cfg):
    return dict(_server.get(_key(cfg)) or {}) if cfg else {}


def _native_songs(cfg, params):
    """Navidrome 原生 API GET /api/song（JWT 登录、401 重登一次）。-> ((歌曲列表, X-Total-Count 或 None), 错误码或 None)。"""
    if not cfg:
        return None, "not_configured"
    if not has_password(cfg):
        # 只有 API Key：原生 API 登录必须用户名 + 密码，apiKey 不认，干脆不请求
        return None, "not_supported"
    pol = policy(cfg)
    key = _key(cfg)
    try:
        with _native_lock:
            st = _native.setdefault(key, {"token": "", "expires": 0})
            for attempt in range(2):
                if not st["token"] or st["expires"] <= time.time():
                    body = json.dumps({"username": cfg["username"], "password": cfg["password"]}).encode()
                    req = urllib.request.Request(cfg["url"] + "/auth/login", data=body,
                        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": _UA})
                    with net.open(req, 18, pol) as response:
                        auth = json.loads(response.read(1024 * 1024).decode("utf-8"))
                    token = auth.get("token") if isinstance(auth, dict) else None
                    if not isinstance(token, str) or not token:
                        return None, "auth"
                    st.update(token=token, expires=time.time() + 3600)
                req = urllib.request.Request(cfg["url"] + "/api/song?" + urllib.parse.urlencode(params),
                    headers={"X-ND-Authorization": "Bearer " + st["token"], "Accept": "application/json", "User-Agent": _UA})
                try:
                    with net.open(req, 18, pol) as response:
                        raw = response.read(3 * 1024 * 1024 + 1)
                        total = response.headers.get("X-Total-Count")
                        refreshed = response.headers.get("X-ND-Authorization", "")
                    if refreshed.startswith("Bearer "):
                        st.update(token=refreshed[7:], expires=time.time() + 3600)
                    if len(raw) > 3 * 1024 * 1024:
                        return None, "too_large"
                    songs = json.loads(raw.decode("utf-8"))
                    if not isinstance(songs, list):
                        return None, "upstream"
                    return (songs, int(total) if total and total.isdigit() else None), None
                except urllib.error.HTTPError as exc:
                    if exc.code == 401 and attempt == 0:
                        st.update(token="", expires=0)
                        continue
                    return None, "upstream"
    except Exception:
        return None, "upstream"
    return None, "upstream"


def native_sorted(cfg, query, offset, sort, urlopen=None):
    """Navidrome 原生 API 全曲库按 created_at 排序分页（原 navidrome_sorted_songs）。"""
    params = {"_sort": "created_at", "_order": "DESC" if sort == "newest" else "ASC",
              "_start": str(offset), "_end": str(offset + 100)}
    if query:
        params["title"] = query
    res, err = _native_songs(cfg, params)
    if err:
        return None, err
    songs, total = res
    has_more = offset + len(songs) < total if total is not None else len(songs) == 100
    return {"songs": songs, "hasMore": has_more}, None


def native_recent(cfg, limit=RECENT_LIMIT):
    """Navidrome 原生 API 按最后播放时间倒序（_sort=play_date，持久层 sort mapping 里有 play_date）。
    没放过的歌 playDate 为空（DESC 时排在最后），遇到就截断。-> (歌曲列表, 错误码或 None)。"""
    res, err = _native_songs(cfg, {"_sort": "play_date", "_order": "DESC", "_start": "0", "_end": str(limit)})
    if err:
        return None, err
    out = []
    for s in res[0]:
        if not isinstance(s, dict):
            continue
        pd = str(s.get("playDate") or "")
        if not pd or pd.startswith("0001-"):        # Go 的零时间 = 从没放过
            break
        out.append(s)
    return out, None


def forget(cfg=None):
    """配置改了：丢掉内存里的原生 token、降级结果和服务器信息。"""
    with _native_lock, _state_lock:
        if cfg is None:
            _native.clear(); _auth_mode.clear(); _server.clear()
        else:
            k = _key(cfg)
            _native.pop(k, None); _auth_mode.pop(k, None); _server.pop(k, None)


def items(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    return []


def to_track(item):
    if not isinstance(item, dict):
        return None
    return track(item.get("id"), item.get("title"), item.get("artist"), item.get("album"),
                 item.get("coverArt"), item.get("duration"))


def check_url(url, allow_http=True):
    """新加的 Subsonic 源：http(s)://主机[:端口][/子路径]，不带查询、账号。返回规整后的地址或抛 ValueError。"""
    url = str(url or "").strip().rstrip("/")
    p = urllib.parse.urlsplit(url)
    if (p.scheme not in (("http", "https") if allow_http else ("https",)) or not p.hostname or p.query
            or p.fragment or p.username or p.password or len(url) > 300):
        raise ValueError("地址要是 http(s)://域名[:端口] 这种，不带查询参数和账号")
    return url


AUTH_MISSING = "填 API Key，或者填用户名和密码"


def check_api_key(v):
    """API Key 只做宽松校验（Navidrome 是 nds_ + 22 位 base62，别的 OpenSubsonic 服务端格式可能不同）。"""
    if v and not re.fullmatch(r"[A-Za-z0-9_.~+/=-]{8,200}", v):
        raise ValueError("API Key 格式不对（Navidrome 的形如 nds_ 开头的一串字母数字）")
    return v


def check_auth(cfg):
    """保存校验（新 Subsonic 源和旧 navidrome.json 共用）：API Key 或 用户名+密码 至少一套。
    用户名清空 = 不再用密码（密码一并清掉：密码字段「留空 = 沿用原值」，没有别的办法删它）。会改 cfg。"""
    check_api_key(cfg.get("apiKey") or "")
    if not cfg.get("username"):
        cfg["password"] = ""
    if cfg.get("username") and not cfg.get("password"):
        raise ValueError("用户名和密码要一起填（只用 API Key 的话把用户名清空）" if cfg.get("apiKey") else AUTH_MISSING)
    if not cfg.get("apiKey") and not has_password(cfg):
        raise ValueError(AUTH_MISSING)
    return cfg


class SubsonicSource(MusicSource):
    type = "subsonic"
    label = "Subsonic 兼容（Navidrome / Airsonic / Gonic / Ampache）"
    FIELDS = (
        {"key": "url", "label": "地址", "kind": "url", "required": True, "placeholder": "https://music.example.com"},
        # 认证至少一套（check_auth）：用户名 + 密码，或 API Key；两套都填 = 全部用账号密码，Key 不用（uses_key）
        {"key": "username", "label": "用户名", "kind": "text"},
        {"key": "password", "label": "密码", "kind": "password", "secret": True},
        {"key": "apiKey", "label": "API Key（没填账号密码时使用）", "kind": "password", "secret": True},
        {"key": "auth", "label": "认证方式", "kind": "select",
         "options": [["", "自动（token，必要时降级明文）"], ["token", "只用 token+salt"], ["plain", "明文密码（hex 编码，老服务端/LDAP）"]]},
        {"key": "direct", "label": "直连播放", "kind": "bool"},
    )

    check_url = staticmethod(check_url)

    @staticmethod
    def validate(cfg):
        check_auth(cfg)

    def __init__(self, sid, cfg, hooks=None):
        MusicSource.__init__(self, sid, cfg)
        self.hooks = hooks or {}

    # 旧 nd 源通过 hooks 走 player/handler 里的 navidrome_*（保持老行为和测试替身）
    def _cfg(self):
        if "config" in self.hooks:
            return self.hooks["config"]()
        c = self.cfg
        if not c.get("url"):
            return None
        out = {"url": c["url"]}
        if c.get("apiKey"):
            out["apiKey"] = c["apiKey"]
        if c.get("username") and c.get("password"):
            out.update(username=c["username"], password=c["password"])
        if not (out.get("apiKey") or out.get("username")):
            return None
        if c.get("auth") in ("token", "plain"):
            out["auth"] = c["auth"]
        return out

    def native_ok(self):
        """Navidrome 原生 API（全曲库按添加时间排序、最近播放）能不能用：要用户名 + 密码。
        原生 API 用 /auth/login 换 JWT，不认 OpenSubsonic 的 apiKey；只填了 Key 就不声明 sort/recent，
        songs() 的非默认排序退回 search3 默认顺序，recent() 报 not_supported。"""
        return has_password(self._cfg())

    def _json(self, endpoint, params=None, timeout=18):
        if "json" in self.hooks:
            return self.hooks["json"](endpoint, params, timeout)
        return json_call(self._cfg(), endpoint, params, timeout)

    def _url(self, endpoint, params=None):
        if "api_url" in self.hooks:
            return self.hooks["api_url"](endpoint, params)
        return api_url(self._cfg(), endpoint, params)

    def _policy(self):
        return policy(self._cfg())

    def configured(self):
        return self._cfg() is not None

    def is_navidrome(self):
        if self.hooks.get("navidrome"):
            return True
        info = server_info(self._cfg())
        if not info or time.time() - info.get("at", 0) > 600:
            self._json("ping", timeout=8)
            info = server_info(self._cfg())
        return info.get("type") == "navidrome"

    def caps(self):
        c = {"playlists", "songs", "search", "lyrics", "cover", "liked"}
        if self.is_navidrome() and self.native_ok():
            c.add("sort")
            c.add("recent")         # 最近播放：只有 Navidrome 的原生 API 能按单曲播放时间排（见 recent()）
        if self.direct_enabled():
            c.add("direct")
        return c

    def direct_enabled(self):
        if "direct" in self.hooks:
            return bool(self.hooks["direct"]())
        return bool(self.cfg.get("direct"))

    def ping(self):
        if not self.configured():
            raise MusicError("not_configured", "还没填完整", 400)
        t0 = time.time()
        data, err = self._json("ping", timeout=12)
        if err:
            # 认证失败时 status=failed，这里不区分细节，避免回传凭据相关信息
            raise MusicError("auth" if err == "auth" else "upstream",
                             "连不上或 API Key 无效（需要 Navidrome 0.65+）" if uses_key(self._cfg()) else "连不上或账号密码不对")
        kind = server_info(self._cfg()).get("type") or ""
        return "连接正常（%.1f 秒%s）" % (time.time() - t0, "，" + kind if kind else "")

    def status(self):
        info = server_info(self._cfg())
        return {"server": info.get("type") or "", "version": info.get("version") or ""}

    def direct_info(self):
        cfg = self._cfg()
        if not cfg or not self.direct_enabled():
            return {"direct": False}
        # 跟随实际用的那套：只用 Key 时给浏览器 apiKey（可在 Navidrome 里撤销），有账号密码时照旧给一次性 md5 token
        q = urllib.parse.urlencode(auth_params(cfg))
        return {"direct": True, "base": cfg["url"], "q": q}

    def playlists(self):
        data, err = self._json("getPlaylists")
        if err:
            raise MusicError("upstream", "Navidrome 歌单读取失败" if self.sid == "nd" else "歌单读取失败")
        out = []
        for item in items((data.get("playlists") or {}).get("playlist")):
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or "")
            if pid:
                try:
                    cnt = int(item.get("songCount") or 0)
                except (TypeError, ValueError):
                    cnt = 0
                out.append({"id": pid, "name": str(item.get("name") or "未命名歌单")[:160], "songCount": cnt})
        return out

    def playlist_tracks(self, pid):
        data, err = self._json("getPlaylist", {"id": pid})
        if err:
            raise MusicError("upstream", "歌单读取失败")
        return [t for t in (to_track(i) for i in items((data.get("playlist") or {}).get("entry"))) if t]

    def liked(self):
        data, err = self._json("getStarred2")
        if err:
            raise MusicError("upstream", "收藏读取失败")
        return [t for t in (to_track(i) for i in items((data.get("starred2") or {}).get("song"))) if t]

    def recent(self):
        """只支持 Navidrome（原生 API 按 play_date 倒序）。其他 Subsonic 服务端没有「最近播放的歌」：
        getAlbumList2 type=recent 给的是专辑，展开成整张专辑的歌会混进没放过的歌，所以不做（能力集里也不声明）。"""
        if not self.is_navidrome():
            raise MusicError("not_supported", "这个音源不支持最近播放", 404)
        if not self.native_ok():          # 只有 API Key：原生 API 登录不了
            raise MusicError("not_supported", "只填了 API Key 时不支持最近播放（要再填用户名和密码）", 404)
        if "recent" in self.hooks:
            data, err = self.hooks["recent"]()
        else:
            data, err = native_recent(self._cfg())
        if err:
            raise MusicError("auth" if err == "auth" else "upstream", "最近播放读取失败")
        return [t for t in (to_track(i) for i in data) if t]

    def songs(self, query, offset, sort):
        # 只有 API Key 时 native_ok() 为假：不报错，按 search3 的默认顺序给（能力集里也没声明 sort，前端不会显示排序）
        if sort != "default" and self.is_navidrome() and self.native_ok():
            if "sorted" in self.hooks:
                data, err = self.hooks["sorted"](query, offset, sort)
            else:
                data, err = native_sorted(self._cfg(), query, offset, sort)
            if err:
                raise MusicError("upstream", "歌曲排序读取失败")
            out = [t for t in (to_track(i) for i in data["songs"]) if t]
            return out, data["hasMore"]
        params = {"query": query, "songCount": "100", "songOffset": str(offset), "artistCount": "0", "albumCount": "0"}
        data, err = self._json("search3", params)
        if err:
            raise MusicError("upstream", "歌曲搜索失败")
        out = [t for t in (to_track(i) for i in items((data.get("searchResult3") or {}).get("song"))) if t]
        if not out and not query and offset == 0 and not self.is_navidrome():
            # Gonic/Airsonic 空关键词 search3 不一定返回全部歌曲：退一步用 "*"（不少服务端当通配）
            data, err = self._json("search3", dict(params, query="*"))
            if not err:
                out = [t for t in (to_track(i) for i in items((data.get("searchResult3") or {}).get("song"))) if t]
        return out, len(out) == 100

    def lyrics(self, tid):
        from wbcore.player import player_lyrics_text
        data, err = self._json("getLyricsBySongId", {"id": tid})
        if not err:
            return player_lyrics_text(data)
        if self.sid == "nd" or self.is_navidrome():
            return "[00:00.00]歌词暂不可用"
        # 非 OpenSubsonic 服务端（Gonic 等）：getSong 拿歌名歌手，再用经典 getLyrics
        song, err = self._json("getSong", {"id": tid})
        s = (song or {}).get("song") or {}
        if err or not s.get("title"):
            return "[00:00.00]歌词暂不可用"
        data, err = self._json("getLyrics", {"artist": str(s.get("artist") or ""), "title": str(s.get("title") or "")})
        text = str(((data or {}).get("lyrics") or {}).get("value") or "").replace("\r", "").strip() if not err else ""
        if not text:
            return "[00:00.00]暂无歌词"
        if "[" in text[:12] and "]" in text[:16]:
            return text[:256 * 1024]
        return ("[00:00.00]" + " ".join(text.split("\n")))[:256 * 1024]

    def stream(self, tid):
        url = self._url("stream", {"id": tid})
        if not url:
            raise MusicError("not_configured", "播放器音源未配置", 503)
        return Stream(url, policy=self._policy())

    def cover(self, cid):
        url = self._url("getCoverArt", {"id": cid, "size": "256"})
        if not url:
            raise MusicError("not_configured", "播放器音源未配置", 503)
        return Stream(url, policy=self._policy())
