"""随手记「链接嵌入」：外站视频/音乐链接 → 白名单 iframe 地址（纯函数，纯标准库）。

只认白名单域名，从链接里解析出 id，再由这里拼标准的嵌入地址——用户给的 URL 本身从不进 iframe。
认不出来（域名不在白名单、不是 http(s)、id 格式不对）一律返回 None，渲染器按普通文字显示。

  B 站      www/m.bilibili.com/video/BV…|av…（?p=N 分 P）、player.bilibili.com/player.html?bvid=…
            → https://player.bilibili.com/player.html?bvid=…&page=N&autoplay=0
  YouTube   youtube.com/watch?v=…、youtu.be/…、/shorts/…、/embed/…、/live/…（t= 起始秒）
            → https://www.youtube.com/embed/<11 位 id>[?start=N]
  腾讯视频  v.qq.com/x/cover/<cid>/<vid>.html、v.qq.com/x/page/<vid>.html、?vid=
            → https://v.qq.com/txp/iframe/player.html?vid=<vid>
  优酷      v.youku.com/v_show/id_<id>.html、player.youku.com/embed/<id>
            → https://player.youku.com/embed/<id>
  网易云    music.163.com/#/song?id=N、music.163.com/song?id=N、y.music.163.com/m/song?id=N
            → https://music.163.com/outchain/player?type=2&id=N&auto=0&height=66
  QQ 音乐   y.qq.com/n/ryqq/songDetail/<songmid>、i.y.qq.com/v8/playsong.html?songmid=…|songid=N
            → https://i.y.qq.com/n2/m/outchain/player/index.html?songmid=…|songid=N&songtype=0
短链（b23.tv、url.cn 等）要联网跳转才知道指向哪里，不支持（按普通文字显示，提示用户贴完整链接）。
"""
import re
from urllib.parse import parse_qs, urlsplit

# 公开页 CSP 的 frame-src 只放这些（按页面实际用到的放）
FRAME_HOSTS = {
    "bilibili": "https://player.bilibili.com",
    "youtube": "https://www.youtube.com",
    "qqvideo": "https://v.qq.com",
    "youku": "https://player.youku.com",
    "netease": "https://music.163.com",
    "qqmusic": "https://i.y.qq.com",
}
NAMES = {"bilibili": "B 站", "youtube": "YouTube", "qqvideo": "腾讯视频", "youku": "优酷", "netease": "网易云音乐",
         "qqmusic": "QQ 音乐"}
AUDIO_PROVIDERS = ("netease", "qqmusic")   # 音乐播放条（矮），其余按 16:9 视频

_BV = re.compile(r"BV[0-9A-Za-z]{10}")
_AV = re.compile(r"av([0-9]{1,12})", re.I)
_YT = re.compile(r"[A-Za-z0-9_-]{11}")
_QQV = re.compile(r"[0-9a-z]{11}")
_YK = re.compile(r"X[A-Za-z0-9]{8,24}={0,2}")
_NUM = re.compile(r"[0-9]{1,15}")
_QQMID = re.compile(r"[0-9A-Za-z]{14}")


def _host(h):
    return (h or "").lower().rstrip(".")


def _q(qs, k):
    v = qs.get(k)
    return v[0] if v else ""


def _int(s, lo, hi):
    if not re.fullmatch(r"[0-9]{1,6}", s or ""):
        return None
    n = int(s)
    return n if lo <= n <= hi else None


def _yt_start(t):
    t = (t or "").strip().lower()
    if re.fullmatch(r"[0-9]{1,6}s?", t):
        return int(t.rstrip("s"))
    m = re.fullmatch(r"(?:([0-9]{1,2})h)?(?:([0-9]{1,3})m)?(?:([0-9]{1,5})s)?", t)
    if m and any(m.groups()):
        return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)
    return None


def parse(url):
    """返回 {provider, name, id, embed, audio} 或 None（不在白名单 / 认不出）。"""
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url or len(url) > 2000 or re.search(r"[\x00-\x20\x7f<>\"'`\\]", url):
        return None
    low = url.lower()
    if not (low.startswith("https://") or low.startswith("http://")):
        return None
    try:
        sp = urlsplit(url)
        host = _host(sp.hostname)
        if sp.port not in (None, 80, 443) or sp.username or sp.password:
            return None
    except ValueError:
        return None
    path = sp.path or "/"
    qs = parse_qs(sp.query, keep_blank_values=False)
    frag = sp.fragment or ""
    out = None
    if host in ("www.bilibili.com", "bilibili.com", "m.bilibili.com"):
        m = re.fullmatch(r"/video/([^/]+)/?", path)
        if m:
            vid = m.group(1)
            page = _int(_q(qs, "p"), 1, 9999) or 1
            if _BV.fullmatch(vid):
                out = ("bilibili", vid, "https://player.bilibili.com/player.html?bvid=%s&page=%d&autoplay=0" % (vid, page))
            else:
                a = _AV.fullmatch(vid)
                if a:
                    out = ("bilibili", "av" + a.group(1),
                           "https://player.bilibili.com/player.html?aid=%s&page=%d&autoplay=0" % (a.group(1), page))
    elif host == "player.bilibili.com" and path == "/player.html":
        bv, aid = _q(qs, "bvid"), _q(qs, "aid")
        page = _int(_q(qs, "page") or _q(qs, "p"), 1, 9999) or 1
        if _BV.fullmatch(bv):
            out = ("bilibili", bv, "https://player.bilibili.com/player.html?bvid=%s&page=%d&autoplay=0" % (bv, page))
        elif _NUM.fullmatch(aid):
            out = ("bilibili", "av" + aid, "https://player.bilibili.com/player.html?aid=%s&page=%d&autoplay=0" % (aid, page))
    elif host in ("www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be", "www.youtube-nocookie.com"):
        vid = ""
        if host == "youtu.be":
            vid = path.strip("/")
        elif path == "/watch":
            vid = _q(qs, "v")
        else:
            m = re.fullmatch(r"/(?:shorts|embed|live|v)/([^/]+)/?", path)
            vid = m.group(1) if m else ""
        if _YT.fullmatch(vid or ""):
            st = _yt_start(_q(qs, "t") or _q(qs, "start"))
            out = ("youtube", vid, "https://www.youtube.com/embed/%s%s" % (vid, ("?start=%d" % st) if st else ""))
    elif host == "v.qq.com":
        vid = _q(qs, "vid")
        if not vid:
            m = re.fullmatch(r"/x/(?:cover/[0-9a-z]{1,40}/|page/)([0-9a-z]+)\.html", path)
            vid = m.group(1) if m else ""
        if _QQV.fullmatch(vid or ""):
            out = ("qqvideo", vid, "https://v.qq.com/txp/iframe/player.html?vid=%s" % vid)
    elif host in ("v.youku.com", "player.youku.com", "m.youku.com"):
        m = re.fullmatch(r"/(?:v_show/id_|embed/|video/id_)([A-Za-z0-9=]+?)(?:\.html)?/?", path)
        vid = m.group(1) if m else ""
        if _YK.fullmatch(vid or ""):
            out = ("youku", vid, "https://player.youku.com/embed/%s" % vid)
    elif host in ("music.163.com", "y.music.163.com", "m.music.163.com"):
        sid = ""
        cand = [(path, qs)]
        if frag.startswith("/"):
            fp = urlsplit(frag)
            cand.append((fp.path, parse_qs(fp.query)))
        for p, q in cand:
            if re.fullmatch(r"(?:/m)?/song/?", p) or p == "/outchain/player":
                if p == "/outchain/player" and _q(q, "type") not in ("2", ""):
                    continue
                sid = _q(q, "id")
                if _NUM.fullmatch(sid or ""):
                    break
                sid = ""
            m = re.fullmatch(r"(?:/m)?/song/([0-9]{1,15})/?", p)
            if m:
                sid = m.group(1)
                break
        if sid:
            out = ("netease", sid, "https://music.163.com/outchain/player?type=2&id=%s&auto=0&height=66" % sid)
    elif host in ("y.qq.com", "i.y.qq.com", "c.y.qq.com"):
        m = re.fullmatch(r"/n/ryqq/songDetail/([0-9A-Za-z]+)/?", path)
        mid = m.group(1) if m else (_q(qs, "songmid") or "")
        sid = _q(qs, "songid")
        if _QQMID.fullmatch(mid):
            out = ("qqmusic", mid, "https://i.y.qq.com/n2/m/outchain/player/index.html?songmid=%s&songtype=0" % mid)
        elif _NUM.fullmatch(sid or ""):
            out = ("qqmusic", sid, "https://i.y.qq.com/n2/m/outchain/player/index.html?songid=%s&songtype=0" % sid)
    if not out:
        return None
    prov, vid, src = out
    return {"provider": prov, "name": NAMES[prov], "id": vid, "embed": src, "audio": prov in AUDIO_PROVIDERS,
            "frame": FRAME_HOSTS[prov], "canon": canon(prov, vid, src)}


def canon(prov, vid, src):
    """标准的播放页地址（插入时写进正文：不带用户链接里的杂七杂八参数，再解析一定得到同一个 embed）。"""
    page = re.search(r"[?&]page=([0-9]+)", src)
    p = int(page.group(1)) if page else 1
    if prov == "bilibili":
        return "https://www.bilibili.com/video/%s%s" % (vid, ("?p=%d" % p) if p > 1 else "")
    if prov == "youtube":
        st = re.search(r"[?&]start=([0-9]+)", src)
        return "https://www.youtube.com/watch?v=%s%s" % (vid, ("&t=%s" % st.group(1)) if st else "")
    if prov == "qqvideo":
        return "https://v.qq.com/x/page/%s.html" % vid
    if prov == "youku":
        return "https://v.youku.com/v_show/id_%s.html" % vid
    if prov == "netease":
        return "https://music.163.com/song?id=%s" % vid
    if "songmid=" in src:
        return "https://y.qq.com/n/ryqq/songDetail/%s" % vid
    return "https://i.y.qq.com/v8/playsong.html?songid=%s" % vid
