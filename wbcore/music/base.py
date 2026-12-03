"""音乐源接口 MusicSource（2026-11-29）。新增 provider 见 docs/PLUGIN_DEV.md「音乐源」。

provider 只和「原始 id」（上游自己的歌曲/歌单/封面编号）打交道；加源前缀、按前缀找源由 wbcore.music 负责。
曲目统一形状：{id, title, artist, album, coverArt, duration}（coverArt 是封面编号，可空）。
出错一律抛 MusicError(code, msg)：msg 是给用户看的中文，不能带地址、账号、令牌、cookie。
"""
import re

# 能力集：前端按它显示/隐藏入口；没声明的就是不支持
CAPS = {
    "playlists": "歌单列表/歌单内歌曲",
    "songs": "全部歌曲分页（空关键词也能列）",
    "search": "搜索",
    "sort": "全部歌曲按加入时间排序（最新/最早）",
    "lyrics": "歌词",
    "cover": "封面",
    "liked": "我喜欢（只读）",
    "daily": "每日推荐",
    "recent": "最近播放（只读，账号/服务端记下的播放记录，新的在前）",
    "direct": "直连播放（浏览器直接从上游拉音频）",
    "login_qr": "扫码登录",
    "like_write": "收藏/取消收藏（暂无 provider 开放）",
}
RAW_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,200}")
RECENT_LIMIT = 100     # 「最近播放」最多列多少首（网易云接口默认也是 100）
# 曲库里的特殊列表：歌单 id 用保留名，(能力, 保留 id, 显示名, 方法名)，顺序就是曲库里的顺序
SPECIAL = (("liked", "_liked", "我喜欢", "liked"), ("daily", "_daily", "每日推荐", "daily"),
           ("recent", "_recent", "最近播放", "recent"))


class MusicError(Exception):
    def __init__(self, code, msg="", status=502, reason=""):
        Exception.__init__(self, msg or code)
        self.code = code          # not_configured / auth / upstream / unplayable / not_supported / bad_id / blocked
        self.msg = msg or "音源出错"
        self.status = status
        self.reason = reason      # unplayable 时：copyright / vip / unknown


class NotSupported(MusicError):
    def __init__(self, what=""):
        MusicError.__init__(self, "not_supported", "这个音源不支持%s" % (what or "该操作"), 404)


class Stream(object):
    """取播放地址的结果：url（服务端代理时请求它）、headers（只在服务端用的认证头）、
    expires（秒级时间戳，0 = 不过期）、direct_url（直连模式下可以给浏览器的地址，None = 不能直连）、policy（net.Policy）。"""

    def __init__(self, url, headers=None, expires=0, direct_url=None, policy=None):
        self.url, self.headers, self.expires, self.direct_url, self.policy = url, headers or {}, expires, direct_url, policy


def track(tid, title="", artist="", album="", cover="", duration=0):
    try:
        duration = max(0, int(float(duration or 0)))
    except (TypeError, ValueError):
        duration = 0
    tid = str(tid or "")
    cover = str(cover or "")
    if not RAW_ID_RE.fullmatch(tid):
        return None
    return {"id": tid, "title": str(title or "未命名曲目")[:240], "artist": str(artist or "")[:160],
            "album": str(album or "")[:200], "coverArt": cover if RAW_ID_RE.fullmatch(cover) else "",
            "duration": min(duration, 7 * 24 * 3600)}


class MusicSource(object):
    """所有方法都可能抛 MusicError。没实现的方法默认 NotSupported；能力集 caps() 要和实现一致。"""
    type = ""            # subsonic / jellyfin / netease …
    label = ""           # 类型的中文名
    FIELDS = ()          # 设置弹窗的字段：[{key, label, kind: text|url|password|select|bool, secret, required, placeholder, options}]

    def __init__(self, sid, cfg):
        self.sid = sid
        self.cfg = cfg or {}

    # ---- 元信息 ----
    def caps(self):
        return set()

    def configured(self):
        return False

    def ping(self):
        """-> 给用户看的一句话（成功）；失败抛 MusicError。"""
        raise NotSupported("测试连接")

    def status(self):
        """设置页展示的额外状态（如网易云登录昵称/VIP），不含任何凭据。"""
        return {}

    def direct_info(self):
        return {"direct": False}

    # ---- 曲库 ----
    def playlists(self):
        raise NotSupported("歌单")

    def playlist_tracks(self, pid):
        raise NotSupported("歌单")

    def songs(self, query, offset, sort):
        """-> (tracks, has_more)，每页 100 首。"""
        raise NotSupported("歌曲列表")

    def liked(self):
        raise NotSupported("我喜欢")

    def daily(self):
        raise NotSupported("每日推荐")

    def recent(self):
        """-> 最近播放的曲目列表（新的在前，最多 RECENT_LIMIT 首）。"""
        raise NotSupported("最近播放")

    def lyrics(self, tid):
        """-> APlayer LRC 文本。"""
        raise NotSupported("歌词")

    def stream(self, tid):
        """-> Stream。每次播放时调用（网易云地址约 20 分钟过期，实时取）。"""
        raise NotSupported("播放")

    def cover(self, cid):
        """-> Stream（url + 服务端认证头），由代理取图片。"""
        raise NotSupported("封面")

    def invalidate_stream(self, tid):
        """代理取音频时上游说地址失效（403/404/410）：丢掉缓存，下次重取。"""
        return None

    def set_liked(self, tid, on):
        raise NotSupported("收藏")
