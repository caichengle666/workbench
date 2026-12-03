"""网易云音乐源（2026-11-29；2026-11-30 改为默认内置直连官方接口）。

非官方协议，风险自负：网易云没有公开 API，这里按它网页端 / PC 客户端的私有协议请求官方域名，协议随时可能变。

两种模式（设置里「接入方式」二选一，cfg["mode"]）：
- builtin（默认）：工作台自己请求 music.163.com（weapi）和 interface.music.163.com（eapi），加密在
  neteasecrypto.py（纯标准库）。官方域名是下面的固定常量 HOSTS，用户改不了，不经用户配置的地址。
- proxy：对接用户自建的 NeteaseCloudMusicApi 兼容服务（老做法，部署见 docs/CONTAINER.md），行为和改版前一致。
  升级前保存的源没有 mode 字段、但填了 API 地址 → 按 proxy 处理（不改变老用户的行为）；可以在设置里改成内置。

参考的开源实现（只学协议和思路，代码自己写，见报告 / docs/PLUGIN_DEV.md §15）：
- NeteaseCloudMusicApi（Binaryify，MIT；镜像 NeteaseCloudMusicApiEnhanced/api-enhanced）util/request.js、module/*：
  各接口的路径和参数、eapi 的 header/cookie 结构（os/appver/deviceId/requestId…）、realIP → X-Real-IP / X-Forwarded-For。
- pyncm（mos9527，Apache-2.0，原仓库已删，看的是存档 fork）：weapi 走 music.163.com、eapi 走客户端域名的分法。
- musicbox（darknessomi，MIT）NEMbox/api.py：扫码登录 unikey → codekey 链接 → client/login 轮询 800–803 的流程。

接口对照（内置模式；crypto 选择以 2026-11-30 实测为准：weapi 的 cloudsearch 回 50000005，改用 eapi）：
  扫码 key      weapi /api/login/qrcode/unikey {type:3}         → {code, unikey}
  扫码状态      weapi /api/login/qrcode/client/login {key,type:3} → 800/801/802/803，803 的登录 cookie 在 Set-Cookie 里
  账号          weapi /api/w/nuser/account/get                  → {account, profile}
  用户歌单      weapi /api/user/playlist {uid, limit, offset}
  歌单曲目      eapi  /api/v6/playlist/detail {id, n:0} 取 trackIds → weapi /api/v3/song/detail（每批 200 首）
  我喜欢        eapi  /api/song/like/get {uid} → ids → song/detail
  每日推荐      weapi /api/v3/discovery/recommend/songs          → data.dailySongs
  最近播放      weapi /api/play-record/song/list {limit:100}     → data.list[].data（歌曲，新的在前）
                主接口出错 / 格式不对时降级 weapi /api/v1/play/record {uid, type:1} → weekData[].song（最近一周听歌排行）
  搜索          eapi  /api/cloudsearch/pc {s, type:1, limit, offset, total}
  歌词          eapi  /api/song/lyric {id, lv:-1, tv:-1, …}
  播放地址      eapi  /api/song/enhance/player/url/v1 {ids:"[id]", level, encodeType:"flac"}
  （搜索、歌词、歌曲详情、播放地址不要求登录：没登录时匿名请求，登录后带上 cookie；歌单类要 uid，必须登录。
   最近播放：官方对匿名 / 失效 cookie 不报 301，而是回 code 200 + 空列表（2026-11-30 实测），所以先用账号接口确认已登录）
  登出          weapi /api/logout

共同规则（两种模式都一样）：
- 登录：二维码 key → 生成二维码（内置模式在服务端画 PNG，unikey 不进响应 JSON）→ 轮询；unikey 只在服务端内存里。
- cookie 存 data/music/netease.json（按源 id 分开，0600，原子写 + 文件锁），只在服务端发给网易云 / 兼容服务，
  不下发前端、不写日志；登出删掉。内置模式存成「MUSIC_U=…; __csrf=…」，和兼容服务的 cookie 串互通，切模式不用重登。
- 播放地址约 20 分钟过期：播放时实时取，内存缓存到过期前 1 分钟（最多 15 分钟）；代理取音频时 CDN 回 403/404/410
  就丢缓存重取一次。取不到（无版权 / VIP / 只能试听）抛 MusicError(unplayable, reason)。
- realIP（可选）：海外服务器上网易云多数歌曲不给地址、部分接口回海外加密结果，填一个中国大陆 IP。内置模式放进
  X-Real-IP / X-Forwarded-For 头，兼容服务模式透传给它的 realIP 参数。
- 外部地址白名单：音频/封面只允许网易云 CDN 域名（CDN_SUFFIXES）且必须解析到公网 IP；跳转逐跳检查。
"""
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from wbcore.music import net
from wbcore.music import neteasecrypto as crypto
from wbcore.music import qrcode
from wbcore.music.base import RECENT_LIMIT, MusicError, MusicSource, Stream, track
from wbcore.music.subsonic import check_url as _check_url

_UA = "Mozilla/5.0 workbench"
# 内置模式的官方域名：固定常量，不读配置（测试里会替换成本机假服务器）
HOSTS = {"web": "https://music.163.com", "eapi": "https://interface.music.163.com"}
UA_WEB = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/124.0.0.0 Safari/537.36")
UA_PC = ("Mozilla/5.0 (Windows NT 10.0; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Safari/537.36 "
         "Chrome/91.0.4472.164 NeteaseMusicDesktop/3.1.29.205117")
CLIENT = {"os": "pc", "appver": "3.1.29.205117", "osver": "Microsoft-Windows-10-Professional-build-19045-64bit",
          "channel": "netease"}
QR_URL = "https://music.163.com/login?codekey="
CDN_SUFFIXES = (".music.126.net", ".126.net", ".127.net", ".netease.com", ".163.com")
QR_TTL = 300
MAX_TRACKS = 2000
CDN_HTTPS = True   # 网易云接口给的音频/封面多是 http://…126.net：服务端取时一律升级成 https（实测海外机器上 http 常 404，
                   # https 正常；也免得中间人改音频）。测试里假 CDN 是明文 http，会把它关掉。
_lock = threading.Lock()
_qr = {}          # sid -> {"key": unikey, "at": 时间}
_urls = {}        # (sid, 歌曲 id) -> (url, 过期时间)
_pics = {}        # (sid, 歌曲 id) -> 封面 url（列表里顺手记下，最多 5000 条）
_status = {}      # sid -> (时间, status dict)
_devices = {}     # sid -> 设备号（还没登录时用；登录后存进 netease.json）
IP_RE = re.compile(r"(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)")
_CK_NAME = re.compile(r"[A-Za-z0-9_.!#$%&'*+^`|~-]{1,64}")
_CK_ATTRS = {"path", "expires", "max-age", "domain", "secure", "httponly", "samesite", "priority", "version", "comment"}
MODES = ("builtin", "proxy")


def _file():
    return state_path("data", "music", "netease.json")


def _flock():
    return _util.FileLock(state_path("data", "music", "netease.lock"))


def _load_all():
    try:
        with open(_file(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        print("[music] netease.json 读不了，当作未登录", flush=True)
        return {}


def _session(sid):
    s = _load_all().get(sid)
    return s if isinstance(s, dict) and s.get("cookie") else None


def _store(sid, value):
    with _lock, _flock():
        d = _load_all()
        if value is None:
            d.pop(sid, None)
        else:
            d[sid] = value
        _util.atomic_write_json(_file(), d, makedirs=True)
    _status.pop(sid, None)


def _vip(v):
    try:
        return int(v or 0) > 0
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- cookie
def cookie_dict(text):
    """cookie 串 -> dict。认三种写法：「a=1; b=2」、兼容服务给的整串 Set-Cookie（带 Path/Expires 等属性，用 ; 或 ;; 隔开），
    以及 Set-Cookie 头列表。属性名、坏名字、带换行的值都丢掉。"""
    items = text if isinstance(text, (list, tuple)) else [text]
    out = {}
    for it in items:
        for part in str(it or "").split(";"):
            k, sep, v = part.partition("=")
            k, v = k.strip(), v.strip()
            if not sep or not _CK_NAME.fullmatch(k) or k.lower() in _CK_ATTRS:
                continue
            if any(c in v for c in "\r\n\x00;") or len(v) > 4096:
                continue
            out[k] = v
    return out


def cookie_str(d):
    return "; ".join("%s=%s" % (k, v) for k, v in d.items())


def _new_device():
    return secrets.token_hex(26).upper()        # 52 位十六进制，和客户端的 deviceId 同形


class NeteaseSource(MusicSource):
    type = "netease"
    label = "网易云音乐（默认内置直连官方接口，也可对接自建 NeteaseCloudMusicApi 兼容服务；非官方协议，风险自负）"
    FIELDS = (
        {"key": "mode", "label": "接入方式", "kind": "select",
         "options": [["builtin", "内置直连（默认，不用另外部署）"], ["proxy", "自建兼容服务（NeteaseCloudMusicApi）"]]},
        {"key": "url", "label": "服务地址", "kind": "url", "show_if": {"mode": "proxy"},
         "placeholder": "自建兼容服务的地址，如 http://127.0.0.1:3000"},
        {"key": "realip", "label": "realIP", "kind": "text", "placeholder": "服务器在海外时填一个中国大陆 IP，可不填"},
        {"key": "level", "label": "音质", "kind": "select",
         "options": [["", "极高（exhigh）"], ["standard", "标准"], ["higher", "较高"], ["lossless", "无损（需 VIP）"]]},
        {"key": "direct", "label": "直连播放", "kind": "bool"},
    )
    check_url = staticmethod(_check_url)

    def __init__(self, sid, cfg):
        cfg = dict(cfg or {})
        if cfg.get("mode") not in MODES:
            # 升级前的源没有 mode：填过兼容服务地址的继续走兼容服务（老行为），否则内置
            cfg["mode"] = "proxy" if cfg.get("url") else "builtin"
        MusicSource.__init__(self, sid, cfg)

    @staticmethod
    def normalize_values(vals):
        """保存前补默认：没给接入方式时，给了服务地址按兼容服务（老接口调用方），否则内置。"""
        if not vals.get("mode"):
            vals["mode"] = "proxy" if str(vals.get("url") or "").strip() else "builtin"
        return vals

    @staticmethod
    def validate(cfg):
        if cfg.get("realip") and not IP_RE.fullmatch(cfg["realip"]):
            raise ValueError("realIP 要是 IPv4 地址")
        if cfg.get("mode") == "proxy" and not cfg.get("url"):
            raise ValueError("「自建兼容服务」要填服务地址")

    @staticmethod
    def forget(sid):
        with _lock:
            for k in [k for k in _urls if k[0] == sid]:
                _urls.pop(k, None)
            _status.pop(sid, None)
            _qr.pop(sid, None)

    @staticmethod
    def drop(sid):
        """源被删：连登录 cookie 一起删。"""
        _devices.pop(sid, None)
        try:
            _store(sid, None)
        except Exception:
            pass

    @property
    def builtin(self):
        return self.cfg.get("mode") != "proxy"

    def configured(self):
        return True if self.builtin else bool(self.cfg.get("url"))

    def caps(self):
        c = {"playlists", "search", "lyrics", "cover", "liked", "daily", "recent", "login_qr"}
        if self.cfg.get("direct"):
            c.add("direct")
        return c

    def _need_login(self):
        return MusicError("auth", "网易云还没登录（设置 → 音乐源 → 扫码登录）", 401)

    # ================================================================ 请求：兼容服务模式（老做法）
    def _policy(self):
        if self.builtin:
            return net.Policy(trusted=list(HOSTS.values()))
        return net.Policy(trusted=[self.cfg.get("url")])

    def _proxy_api(self, path, params=None, auth=True, timeout=15):
        if not self.configured():
            raise MusicError("not_configured", "还没填兼容服务地址", 400)
        params = dict(params or {})
        params["timestamp"] = str(int(time.time() * 1000))
        body = {}
        if self.cfg.get("realip"):
            body["realIP"] = self.cfg["realip"]
        if auth:
            s = _session(self.sid)
            if not s:
                raise self._need_login()
            body["cookie"] = s["cookie"]
        url = self.cfg["url"] + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=urllib.parse.urlencode(body).encode("utf-8"), method="POST",
                                     headers={"User-Agent": _UA, "Accept": "application/json",
                                              "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with net.open(req, timeout, self._policy()) as resp:
                data = net.read_json(resp)
        except urllib.error.HTTPError as e:
            # 该服务出错时也回 JSON（如 301 需要登录）
            try:
                data = json.loads(e.read(256 * 1024).decode("utf-8"))
            except Exception:
                raise MusicError("upstream", "网易云接口出错")
        except net.Blocked:
            raise MusicError("blocked", "地址不允许")
        except Exception:
            raise MusicError("upstream", "连不上网易云兼容服务")
        if not isinstance(data, dict):
            raise MusicError("upstream", "网易云接口返回格式不对")
        code = data.get("code")
        if code in (301, 302) or (isinstance(data.get("data"), dict) and data["data"].get("code") == 301):
            raise MusicError("auth", "网易云登录已失效，请重新扫码", 401)
        return data

    # ================================================================ 请求：内置模式
    def _device(self, sess):
        if sess and sess.get("device"):
            return str(sess["device"])
        with _lock:
            dev = _devices.setdefault(self.sid, _new_device())
        if sess:            # 从兼容服务模式切过来的老登录没有设备号：补存一个，以后固定用它
            try:
                _store(self.sid, dict(sess, device=dev))
            except Exception:
                pass
        return dev

    def _headers(self, ua):
        h = {"User-Agent": ua, "Accept": "application/json, text/plain, */*",
             "Content-Type": "application/x-www-form-urlencoded"}
        if self.cfg.get("realip"):
            h["X-Real-IP"] = self.cfg["realip"]
            h["X-Forwarded-For"] = self.cfg["realip"]
        return h

    def build_request(self, kind, path, data, sess):
        """-> urllib Request。kind = weapi / eapi，path 是 /api/… 形式。单列出来方便测试请求构造。"""
        ck = cookie_dict(sess["cookie"]) if sess else {}
        device = self._device(sess)
        csrf = ck.get("__csrf", "")
        data = dict(data)
        if kind == "weapi":
            data["csrf_token"] = csrf
            cookies = dict(CLIENT, __remember_me="true", deviceId=device)
            cookies.update(ck)
            h = self._headers(UA_WEB)
            h["Referer"] = HOSTS["web"]
            h["Origin"] = HOSTS["web"]
            h["Cookie"] = cookie_str(cookies)
            url = HOSTS["web"] + "/weapi/" + path[len("/api/"):]
            form = crypto.weapi(data)
        elif kind == "eapi":
            header = {"osver": CLIENT["osver"], "deviceId": device, "os": CLIENT["os"], "appver": CLIENT["appver"],
                      "versioncode": "140", "mobilename": "", "buildver": str(int(time.time())),
                      "resolution": "1920x1080", "__csrf": csrf, "channel": CLIENT["channel"],
                      "requestId": "%d_%04d" % (time.time() * 1000, secrets.randbelow(1000))}
            for k in ("MUSIC_U", "MUSIC_A", "NMTID"):
                if ck.get(k):
                    header[k] = ck[k]
            data["header"] = header
            data["e_r"] = False
            h = self._headers(UA_PC)
            h["Cookie"] = "; ".join("%s=%s" % (urllib.parse.quote(k, safe=""), urllib.parse.quote(str(v), safe=""))
                                    for k, v in header.items())
            url = HOSTS["eapi"] + "/eapi/" + path[len("/api/"):]
            form = crypto.eapi(path, data)
        else:
            raise ValueError(kind)
        return urllib.request.Request(url, data=urllib.parse.urlencode(form).encode("ascii"), headers=h, method="POST")

    def _direct(self, kind, path, data=None, auth=True, timeout=15, want_cookies=False, special=()):
        sess = _session(self.sid)
        if auth and not sess:
            raise self._need_login()
        req = self.build_request(kind, path, data or {}, sess)
        set_cookies = []
        try:
            with net.open(req, timeout, self._policy()) as resp:
                hd = getattr(resp, "headers", None)
                set_cookies = (hd.get_all("Set-Cookie") if hd is not None and hasattr(hd, "get_all") else None) or []
                body = net.read_json(resp, limit=8 * 1024 * 1024)
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read(256 * 1024).decode("utf-8"))
            except Exception:
                print("[music] 网易云接口 HTTP %s（%s）" % (e.code, path), flush=True)
                raise MusicError("upstream", "网易云接口出错（HTTP %s）" % e.code)
        except net.Blocked:
            raise MusicError("blocked", "地址不允许")
        except ValueError:
            raise MusicError("upstream", "网易云接口返回格式不对")
        except Exception as e:
            print("[music] 连不上网易云（%s）：%s" % (path, type(e).__name__), flush=True)
            raise MusicError("upstream", "连不上网易云，请检查服务器网络")
        if not isinstance(body, dict):
            raise MusicError("upstream", "网易云接口返回格式不对")
        if body.get("abroad"):
            raise MusicError("upstream", "网易云限制了海外访问：请在音乐源设置里填 realIP（一个中国大陆 IP）")
        code = body.get("code")
        try:
            code = int(code) if code is not None else 200
        except (TypeError, ValueError):
            code = 0
        if code in special:
            pass
        elif code in (301, 302):
            if sess:
                raise MusicError("auth", "网易云登录已失效，请重新扫码", 401)
            raise self._need_login()
        elif code == 460:
            raise MusicError("upstream", "网易云拒绝了请求（多见于海外服务器）：可在音乐源设置里填 realIP")
        elif code in (-462, 8810, 8821):
            raise MusicError("upstream", "网易云要求安全验证，暂时用不了，请稍后再试")
        elif code in (405, 406, 509):
            raise MusicError("upstream", "请求太频繁，网易云暂时拒绝，请稍后再试")
        elif code != 200:
            print("[music] 网易云接口返回 code=%s（%s）" % (code, path), flush=True)
            raise MusicError("upstream", "网易云接口出错（代码 %s）" % code)
        body["code"] = code
        return (body, set_cookies) if want_cookies else body

    # ================================================================ 登录
    def qr_start(self):
        if self.builtin:
            r = self._direct("weapi", "/api/login/qrcode/unikey", {"type": 3}, auth=False)
            key = str(r.get("unikey") or "")
            if not key or len(key) > 200 or not re.fullmatch(r"[A-Za-z0-9-]+", key):
                raise MusicError("upstream", "拿不到登录二维码")
            img = qrcode.data_url(QR_URL + key)
        else:
            r = self._proxy_api("/login/qr/key", auth=False)
            key = str(((r.get("data") or {}).get("unikey")) or r.get("unikey") or "")
            if not key or len(key) > 200:
                raise MusicError("upstream", "拿不到登录二维码")
            r = self._proxy_api("/login/qr/create", {"key": key, "qrimg": "true"}, auth=False)
            data = r.get("data") or {}
            img = str(data.get("qrimg") or "")
            if not (img.startswith("data:image/") and len(img) < 200 * 1024):
                url = str(data.get("qrurl") or "")
                img = qrcode.data_url(url) if url.startswith(QR_URL) and len(url) < 200 else ""
        with _lock:
            _qr[self.sid] = {"key": key, "at": time.time()}
        if not img:
            raise MusicError("upstream", "拿不到登录二维码")
        return {"ok": True, "ttl": QR_TTL, "img": img}

    def _qr_poll(self, key):
        """-> (code, 昵称, cookie 串或 "")。"""
        if self.builtin:
            r, sc = self._direct("weapi", "/api/login/qrcode/client/login", {"key": key, "type": 3}, auth=False,
                                 want_cookies=True, special=(800, 801, 802, 803))
            cookie = ""
            if r.get("code") == 803:
                ck = cookie_dict(sc)
                ck.update({k: v for k, v in cookie_dict(str(r.get("cookie") or "")).items() if k not in ck})
                cookie = cookie_str(ck) if ck.get("MUSIC_U") else ""
            return r.get("code"), str(r.get("nickname") or ""), cookie
        r = self._proxy_api("/login/qr/check", {"key": key}, auth=False)
        return r.get("code"), str(r.get("nickname") or ""), str(r.get("cookie") or "")

    def qr_check(self):
        with _lock:
            q = dict(_qr.get(self.sid) or {})
        if not q or time.time() - q["at"] > QR_TTL:
            return {"ok": True, "state": "expired"}
        code, nick, cookie = self._qr_poll(q["key"])
        if code == 800:
            with _lock:
                _qr.pop(self.sid, None)
            return {"ok": True, "state": "expired"}
        if code == 801:
            return {"ok": True, "state": "waiting"}
        if code == 802:
            return {"ok": True, "state": "scanned", "nickname": nick[:40]}
        if code == 803:
            if not cookie or "\n" in cookie or len(cookie) > 16 * 1024:
                raise MusicError("upstream", "登录成功但没拿到凭据")
            with _lock:
                _qr.pop(self.sid, None)
            sess = {"cookie": cookie, "at": int(time.time())}
            if self.builtin:
                sess["device"] = self._device(None)
            _store(self.sid, sess)
            st = self.status(refresh=True)
            sess = _session(self.sid) or {}
            if st.get("logged_in"):
                sess.update(uid=st.get("uid"), nickname=st.get("nickname"), avatar=st.get("avatar"), vip=st.get("vip"))
                _store(self.sid, sess)
            return {"ok": True, "state": "ok", "nickname": st.get("nickname", ""), "vip": st.get("vip", False)}
        return {"ok": True, "state": "waiting"}

    def logout(self):
        if _session(self.sid):
            try:
                self._direct("weapi", "/api/logout") if self.builtin else self._proxy_api("/logout")
            except MusicError:
                pass
        _store(self.sid, None)
        _devices.pop(self.sid, None)
        self.forget(self.sid)
        return {"ok": True}

    def status(self, refresh=False):
        """{logged_in, nickname, avatar, vip, uid?}；网络不通时用登录时记下的资料。不含 cookie。"""
        sess = _session(self.sid)
        if not sess:
            return {"logged_in": False}
        hit = _status.get(self.sid)
        if hit and not refresh and time.time() - hit[0] < 120:
            return dict(hit[1])
        try:
            if self.builtin:
                r = self._direct("weapi", "/api/w/nuser/account/get")
            else:
                r = self._proxy_api("/login/status")
            d = r.get("data") if isinstance(r.get("data"), dict) else r
            prof = d.get("profile") or {}
            acct = d.get("account") or {}
            if not prof and not acct.get("id"):
                out = {"logged_in": False, "expired": True}
            else:
                out = {"logged_in": True, "uid": str(prof.get("userId") or acct.get("id") or ""),
                       "nickname": str(prof.get("nickname") or "")[:40],
                       "avatar": str(prof.get("avatarUrl") or "")[:500],
                       "vip": _vip(prof.get("vipType")) or _vip(acct.get("vipType"))}
        except MusicError as e:
            if e.code == "auth":
                out = {"logged_in": False, "expired": True}
            else:
                out = {"logged_in": True, "uid": sess.get("uid") or "", "nickname": sess.get("nickname") or "",
                       "avatar": sess.get("avatar") or "", "vip": bool(sess.get("vip")), "offline": True}
        _status[self.sid] = (time.time(), out)
        return dict(out)

    def _uid(self):
        st = self.status()
        if not st.get("logged_in") or not st.get("uid"):
            raise self._need_login()
        return st["uid"]

    def ping(self):
        t0 = time.time()
        if self.builtin:
            self._direct("weapi", "/api/login/qrcode/unikey", {"type": 3}, auth=False)   # 官方接口通不通、加密对不对
            how = "内置直连"
        else:
            self._proxy_api("/login/qr/key", auth=False)   # 服务本身通不通
            how = "兼容服务"
        st = self.status(refresh=True)
        if st.get("logged_in"):
            return "连接正常（%s，%.1f 秒），已登录：%s%s" % (how, time.time() - t0, st.get("nickname") or "",
                                                       "（VIP）" if st.get("vip") else "")
        return "连接正常（%s，%.1f 秒），还没登录，请扫码" % (how, time.time() - t0)

    # ================================================================ 曲库
    def _track(self, s):
        if not isinstance(s, dict):
            return None
        sid = str(s.get("id") or "")
        al = s.get("al") or s.get("album") or {}
        ar = s.get("ar") or s.get("artists") or []
        pic = str(al.get("picUrl") or "")
        if pic and sid:
            if len(_pics) > 5000:
                _pics.clear()
            _pics[(self.sid, sid)] = pic
        return track(sid, s.get("name"), " / ".join(str(a.get("name") or "") for a in ar[:4] if isinstance(a, dict)),
                     al.get("name"), sid if pic else "", (s.get("dt") or s.get("duration") or 0) / 1000.0)

    def _tracks(self, songs):
        return [t for t in (self._track(s) for s in songs or []) if t]

    def playlists(self):
        uid = self._uid()
        if self.builtin:
            r = self._direct("weapi", "/api/user/playlist", {"uid": uid, "limit": 1000, "offset": 0, "includeVideo": True})
        else:
            r = self._proxy_api("/user/playlist", {"uid": uid, "limit": "1000"})
        out = []
        for p in r.get("playlist") or []:
            if not isinstance(p, dict) or not p.get("id"):
                continue
            if p.get("specialType") == 5:      # 「我喜欢的音乐」单独作为「我喜欢」入口
                continue
            out.append({"id": str(p["id"]), "name": str(p.get("name") or "未命名歌单")[:160],
                        "songCount": int(p.get("trackCount") or 0)})
        return out

    def playlist_tracks(self, pid):
        if not pid.isdigit():
            raise MusicError("bad_id", "歌单编号无效", 400)
        if self.builtin:
            r = self._direct("eapi", "/api/v6/playlist/detail", {"id": pid, "n": 0, "s": 8}, timeout=25)
            ids = []
            for t in ((r.get("playlist") or {}).get("trackIds") or []):
                tid = str(t.get("id") if isinstance(t, dict) else "")
                if tid.isdigit():
                    ids.append(tid)
            return self._detail(ids[:MAX_TRACKS])
        out, offset = [], 0
        while offset < MAX_TRACKS:
            r = self._proxy_api("/playlist/track/all", {"id": pid, "limit": "500", "offset": str(offset)}, timeout=25)
            songs = r.get("songs") or []
            out.extend(self._tracks(songs))
            if len(songs) < 500:
                break
            offset += 500
        return out

    def _detail(self, ids):
        out = []
        for i in range(0, len(ids), 200):
            part = ids[i:i + 200]
            if self.builtin:
                c = "[" + ",".join('{"id":%s}' % x for x in part if x.isdigit()) + "]"
                r = self._direct("weapi", "/api/v3/song/detail", {"c": c}, auth=False, timeout=25)
            else:
                r = self._proxy_api("/song/detail", {"ids": ",".join(part)}, timeout=25)
            out.extend(self._tracks(r.get("songs")))
        return out

    def liked(self):
        uid = self._uid()
        if self.builtin:
            r = self._direct("eapi", "/api/song/like/get", {"uid": uid})
        else:
            r = self._proxy_api("/likelist", {"uid": uid})
        ids = [str(i) for i in (r.get("ids") or []) if str(i).isdigit()][:1000]
        return self._detail(ids) if ids else []

    def daily(self):
        if self.builtin:
            r = self._direct("weapi", "/api/v3/discovery/recommend/songs", {})
        else:
            r = self._proxy_api("/recommend/songs")
        return self._tracks(((r.get("data") or {}).get("dailySongs")) or r.get("recommend") or [])

    def recent(self):
        """最近播放的歌（新的在前，最多 RECENT_LIMIT 首）。
        主接口：play-record/song/list（和网页版「最近播放」同一份数据，按时间倒序）；它出错或返回格式变了，
        降级到 v1/play/record type=1（最近一周听歌排行，按播放次数排，不是严格的时间顺序，但至少有歌）。
        登录失效（auth）不降级，直接让用户重新扫码。"""
        uid = self._uid()                      # 官方对没登录不报 301（回空列表），这里先确认登录
        try:
            if self.builtin:
                r = self._direct("weapi", "/api/play-record/song/list", {"limit": RECENT_LIMIT})
            else:
                r = self._proxy_api("/record/recent/song", {"limit": str(RECENT_LIMIT)})
            data = r.get("data")
            rows = data.get("list") if isinstance(data, dict) else None
            if isinstance(rows, list):
                return self._recent_rows([x.get("data") for x in rows
                                          if isinstance(x, dict) and str(x.get("resourceType") or "SONG").upper() == "SONG"])
            print("[music] 网易云最近播放返回格式不对，改用最近一周听歌排行", flush=True)
            first = MusicError("upstream", "网易云最近播放返回格式不对")
        except MusicError as e:
            if e.code == "auth":
                raise
            print("[music] 网易云最近播放出错（%s），改用最近一周听歌排行" % e.code, flush=True)
            first = e
        try:
            if self.builtin:
                r = self._direct("weapi", "/api/v1/play/record", {"uid": uid, "type": 1}, special=(-2,))
            else:
                r = self._proxy_api("/user/record", {"uid": uid, "type": "1"})
        except MusicError as e:
            if e.code == "auth":
                raise
            raise first                         # 两个都不行：报主接口的错
        rows = r.get("weekData")
        if r.get("code") not in (200, None) or not isinstance(rows, list):     # -2 无权限等：报主接口的错
            raise first
        return self._recent_rows([x.get("song") for x in rows if isinstance(x, dict)])

    def _recent_rows(self, songs):
        out, seen = [], set()
        for t in self._tracks(songs):
            if t["id"] in seen:
                continue
            seen.add(t["id"])
            out.append(t)
            if len(out) >= RECENT_LIMIT:
                break
        return out

    def songs(self, query, offset, sort):
        if not query:
            return [], False
        if self.builtin:
            r = self._direct("eapi", "/api/cloudsearch/pc",
                             {"s": query, "type": 1, "limit": 100, "offset": int(offset), "total": True}, auth=False)
        else:
            r = self._proxy_api("/cloudsearch", {"keywords": query, "type": "1", "limit": "100", "offset": str(offset)})
        res = r.get("result") or {}
        out = self._tracks(res.get("songs"))
        total = res.get("songCount")
        more = offset + 100 < int(total) if isinstance(total, int) else len(out) == 100
        return out, more

    def lyrics(self, tid):
        if not tid.isdigit():
            return "[00:00.00]暂无歌词"
        if self.builtin:
            r = self._direct("eapi", "/api/song/lyric", {"id": tid, "tv": -1, "lv": -1, "rv": -1, "kv": -1, "_nmclfl": 1}, auth=False)
        else:
            r = self._proxy_api("/lyric", {"id": tid})
        text = str(((r.get("lrc") or {}).get("lyric")) or "").replace("\r", "").strip()
        if not text:
            return "[00:00.00]暂无歌词" if not r.get("nolyric") else "[00:00.00]纯音乐，请欣赏"
        return text[:256 * 1024]

    # ================================================================ 播放
    def _cdn_policy(self):
        return net.Policy(trusted=[] if self.builtin else [self.cfg.get("url")], suffixes=CDN_SUFFIXES)

    @staticmethod
    def _https(url, pol):
        """CDN 地址 http → https（信任主机——自建兼容服务本身——的地址不动）。"""
        if url.startswith("http://") and net.split_host(url) and not pol.is_trusted(url):
            return "https://" + url[len("http://"):]
        return url

    def avatar_stream(self, url):
        """设置页头像代理用：CDN 白名单 + 公网校验，http 升级 https。"""
        pol = self._cdn_policy()
        return Stream(self._https(url, pol) if CDN_HTTPS else url, policy=pol)

    def invalidate_stream(self, tid):
        _urls.pop((self.sid, tid), None)

    def _song_url(self, tid):
        level = self.cfg.get("level") or "exhigh"
        if self.builtin:
            r = self._direct("eapi", "/api/song/enhance/player/url/v1",
                             {"ids": "[%s]" % tid, "level": level, "encodeType": "flac"}, auth=False)
        else:
            r = self._proxy_api("/song/url/v1", {"id": tid, "level": level})
        return next((x for x in (r.get("data") or []) if isinstance(x, dict)), {})

    def stream(self, tid):
        if not tid.isdigit():
            raise MusicError("bad_id", "曲目编号无效", 400)
        hit = _urls.get((self.sid, tid))
        now = time.time()
        if not hit or hit[1] <= now:
            item = self._song_url(tid)
            url = str(item.get("url") or "")
            if not url or item.get("freeTrialInfo"):
                fee = item.get("fee")
                reason = "vip" if (item.get("freeTrialInfo") or fee in (1, 4)) else "copyright"
                raise MusicError("unplayable", "这首歌暂时放不了（版权/VIP）", 404, reason=reason)
            try:
                expi = int(item.get("expi") or 1200)
            except (TypeError, ValueError):
                expi = 1200
            hit = (url, now + max(30, min(expi, 960) - 60))
            _urls[(self.sid, tid)] = hit
            if len(_urls) > 2000:
                for k in [k for k, v in list(_urls.items()) if v[1] <= now]:
                    _urls.pop(k, None)
        url = hit[0]
        pol = self._cdn_policy()
        try:
            pol.check(url)
        except net.Blocked:
            _urls.pop((self.sid, tid), None)
            print("[music] 网易云返回的播放地址不在白名单，已拒绝", flush=True)
            raise MusicError("blocked", "音频地址不允许", 502)
        secure = self._https(url, pol)
        direct = secure if self.cfg.get("direct") else None        # 给浏览器的一定是 https，避免混合内容
        return Stream(secure if CDN_HTTPS else url, expires=hit[1], direct_url=direct, policy=pol)

    def cover(self, cid):
        if not cid.isdigit():
            raise MusicError("bad_id", "封面编号无效", 400)
        pic = _pics.get((self.sid, cid))
        if not pic:
            self._detail([cid])
            pic = _pics.get((self.sid, cid))
        if not pic:
            raise MusicError("upstream", "封面不可用")
        pol = self._cdn_policy()
        if CDN_HTTPS:
            pic = self._https(pic, pol)
        return Stream(pic + ("&" if "?" in pic else "?") + "param=256y256", policy=pol)


from wbcore import util as _util  # noqa: E402
from wbcore.config import state_path  # noqa: E402
