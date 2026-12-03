"""可选：公众号 JS-SDK 分享卡片（没填 AppID/AppSecret 时整块不启用，公开页不加载任何微信脚本）。

插件页填「公众号 AppID」「公众号 AppSecret」（存成密钥文件，权限 600，只给打码后的样子，不回传前端）。
填了以后：服务端取 access_token → jsapi_ticket（各缓存到过期前 5 分钟，内存 + data/notes/wx_cache.json 600），
按微信文档给当前页面地址签名，公开页 wx.config 后调用 updateAppMessageShareData / updateTimelineShareData。
任何一步出错都只是不加载 SDK（公开页照常显示，分享退回普通链接），失败后 60 秒内不再请求微信接口。
注意：公众号后台要把公开页的域名加进「JS 接口安全域名」，否则 wx.config 会失败（同样只是没有卡片）。

签名（微信 JS-SDK 文档附录 1）：sha1("jsapi_ticket=…&noncestr=…&timestamp=…&url=…")，url 不含 # 及后面的部分。
"""
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
import urllib.request

APPID_KEY, SECRET_KEY = "notes_wx_appid", "notes_wx_secret"
APPID_ENV, SECRET_ENV = "WB_NOTES_WX_APPID", "WB_NOTES_WX_SECRET"
TOKEN_URL = "https://api.weixin.qq.com/cgi-bin/token"
TICKET_URL = "https://api.weixin.qq.com/cgi-bin/ticket/getticket"
SDK_URL = "https://res.wx.qq.com/open/js/jweixin-1.6.0.js"
EARLY = 300          # 提前 5 分钟当作过期
FAIL_HOLD = 60       # 出错后 60 秒内不再请求

_urlopen = urllib.request.urlopen   # 测试替换
_lock = threading.Lock()
_mem = {"key": "", "token": "", "token_exp": 0, "ticket": "", "ticket_exp": 0, "fail_until": 0}


def creds():
    appid = (_read_secret(APPID_KEY, APPID_ENV) or "").strip()
    sec = (_read_secret(SECRET_KEY, SECRET_ENV) or "").strip()
    return (appid, sec) if appid and sec else (None, None)


def configured():
    return creds()[0] is not None


def sign(ticket, noncestr, timestamp, url):
    url = url.split("#", 1)[0]
    raw = "jsapi_ticket=%s&noncestr=%s&timestamp=%s&url=%s" % (ticket, noncestr, timestamp, url)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _cache_file():
    return os.path.join(core.root(), "wx_cache.json")


def _load_disk(key):
    try:
        with open(_cache_file(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get("key") == key:
            for k in ("token", "token_exp", "ticket", "ticket_exp"):
                _mem[k] = d.get(k) or ("" if k in ("token", "ticket") else 0)
    except (OSError, ValueError):
        pass


def _save_disk():
    try:
        core.ensure_dirs()
        core._write_json(_cache_file(), {k: _mem[k] for k in ("key", "token", "token_exp", "ticket", "ticket_exp")})
    except OSError:
        pass


def _get(url, params):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": UA})
    with _urlopen(req, timeout=8) as r:
        d = json.loads(r.read(64 * 1024).decode("utf-8"))
    if not isinstance(d, dict):
        raise ValueError("bad response")
    return d


def ticket(now=None):
    """拿到有效的 jsapi_ticket（必要时刷新 access_token）；不可用返回 None。不打印 token/ticket。"""
    appid, sec = creds()
    if not appid:
        return None
    now = now or time.time()
    key = hashlib.sha256((appid + "\0" + sec).encode("utf-8")).hexdigest()[:16]
    with _lock:
        if _mem["key"] != key:
            _mem.update(key=key, token="", token_exp=0, ticket="", ticket_exp=0, fail_until=0)
            _load_disk(key)
        if _mem["ticket"] and _mem["ticket_exp"] > now:
            return _mem["ticket"]
        if _mem["fail_until"] > now:
            return None
        try:
            for attempt in range(2):
                if not (_mem["token"] and _mem["token_exp"] > now):
                    d = _get(TOKEN_URL, {"grant_type": "client_credential", "appid": appid, "secret": sec})
                    if not d.get("access_token"):
                        raise ValueError("token errcode %s" % d.get("errcode"))
                    _mem["token"] = str(d["access_token"])
                    _mem["token_exp"] = now + max(60, int(d.get("expires_in") or 7200) - EARLY)
                d = _get(TICKET_URL, {"access_token": _mem["token"], "type": "jsapi"})
                if d.get("errcode") in (40001, 40014, 42001) and attempt == 0:   # token 失效：重拿一次
                    _mem["token"], _mem["token_exp"] = "", 0
                    continue
                if d.get("errcode") not in (0, None) or not d.get("ticket"):
                    raise ValueError("ticket errcode %s" % d.get("errcode"))
                _mem["ticket"] = str(d["ticket"])
                _mem["ticket_exp"] = now + max(60, int(d.get("expires_in") or 7200) - EARLY)
                _save_disk()
                return _mem["ticket"]
        except Exception as e:
            _mem["fail_until"] = now + FAIL_HOLD
            print("[notes] 公众号 JS-SDK 暂不可用：%s" % type(e).__name__, flush=True)
            return None
    return None


def config_for(url, now=None):
    """给公开页：{appId, timestamp, nonceStr, signature} 或 None（不加载 SDK）。"""
    appid, _ = creds()
    if not appid:
        return None
    t = ticket(now)
    if not t:
        return None
    ts = str(int(now or time.time()))
    nonce = secrets.token_hex(8)
    return {"appId": appid, "timestamp": ts, "nonceStr": nonce, "signature": sign(t, nonce, ts, url)}


def reset():
    with _lock:
        _mem.update(key="", token="", token_exp=0, ticket="", ticket_exp=0, fail_until=0)


from wbcore.config import UA, _read_secret  # noqa: E402
from packs.notes import core  # noqa: E402
