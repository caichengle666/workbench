"""音乐源：网易云。
NeteaseTest：「自建兼容服务」模式（对接 NeteaseCloudMusicApi）——二维码登录（等待/已扫/确认/过期）、歌单/我喜欢/每日推荐/搜索、
播放地址实时取 + 过期重取（CDN 403、到期）、无版权/VIP 跳过、realIP 透传、直连 302、SSRF、cookie 不外泄（所有响应和日志）。
NeteaseBuiltinTest：「内置直连」模式（默认）——假的官方服务器（music.163.com / interface.music.163.com 换成本机端口）
按真协议解 weapi / eapi 请求体、核对请求头（UA、Referer、Cookie、csrf、realIP）、用 Set-Cookie 下发登录凭据；
覆盖同样的能力 + 错误映射（301/460/-462/海外/HTTP 500/连不上）+ 老配置兼容与切换模式不丢登录。
NeteaseLiveTest：设 WB_NETEASE_LIVE=1 才跑，真的匿名请求一次网易云（二维码 key、搜索、歌词、播放地址、最近播放未登录映射）。
最近播放（2026-11-30）：两种模式都覆盖主接口、降级、未登录 / 失效、空列表。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
from tests import music_testkit as K  # noqa: I001

import base64
import contextlib
import json
import os
import re
import socket
import time
import unittest
from unittest.mock import patch

import urllib.parse

from wbcore import music
from wbcore.music import net, netease
from wbcore.music import neteasecrypto as C

QR_IMG = "data:image/png;base64," + base64.b64encode(K.fake_qr_png()).decode()
COVER_PNG = K.png(64, 64, lambda x, y: (220 - x * 2, 60 + y * 2, 70))
COOKIE = "MUSIC_U=COOKIE-SECRET-0123456789; __csrf=csrf-SECRET"
CDN_HOST = "m7.music.126.net"
AUDIO = b"netease-audio-" * 20
CDN = {"port": 80}


def song(i, pic=True):
    return {"id": i, "name": "歌%d" % i, "ar": [{"name": "歌手"}], "al": {"name": "专辑", "picUrl": "http://p1.music.126.net:%d/x%d.jpg" % (CDN["port"], i) if pic else ""},
            "dt": 200500}


def ne_route(seen, cdn_port):
    def route(req):
        p, q, form = req["path"], req["q"], req["form"]
        seen.setdefault("calls", []).append(p)
        seen.setdefault("realip", set()).add(form.get("realIP"))
        if p == "/login/qr/key":
            return 200, {}, {"code": 200, "data": {"code": 200, "unikey": "UNIKEY-1"}}
        if p == "/login/qr/create":
            assert q["key"] == "UNIKEY-1" and q["qrimg"] == "true"
            return 200, {}, {"code": 200, "data": {"qrurl": "https://music.163.com/login?codekey=UNIKEY-1",
                                                   "qrimg": QR_IMG}}
        if p == "/login/qr/check":
            st = seen.get("qr", 801)
            if st == 803:
                return 200, {}, {"code": 803, "message": "授权登陆成功", "cookie": COOKIE}
            if st == 802:
                return 200, {}, {"code": 802, "message": "待确认", "nickname": "小明", "avatarUrl": "x"}
            return 200, {}, {"code": st}
        if form.get("cookie") != COOKIE:
            return 200, {}, {"code": 301, "msg": "需要登录"}
        if p == "/login/status":
            return 200, {}, {"data": {"code": 200, "account": {"id": 42, "vipType": 11},
                                      "profile": {"userId": 42, "nickname": "测试用户", "avatarUrl": "http://p1.music.126.net:%d/a.jpg" % CDN["port"], "vipType": 11}}}
        if p == "/logout":
            return 200, {}, {"code": 200}
        if p == "/user/playlist":
            assert q["uid"] == "42"
            return 200, {}, {"code": 200, "playlist": [{"id": 1, "name": "测试用户喜欢的音乐", "specialType": 5, "trackCount": 9},
                                                       {"id": 7, "name": "跑步", "trackCount": 2}]}
        if p == "/playlist/track/all":
            return 200, {}, {"code": 200, "songs": [song(100), song(200)]}
        if p == "/likelist":
            return 200, {}, {"code": 200, "ids": [100, 300]}
        if p == "/song/detail":
            return 200, {}, {"code": 200, "songs": [song(int(i)) for i in q["ids"].split(",")]}
        if p == "/recommend/songs":
            return 200, {}, {"code": 200, "data": {"dailySongs": [song(555)]}}
        if p == "/record/recent/song":
            assert q["limit"] == "100"
            if seen.get("proxy_recent_missing"):            # 老版本兼容服务没有这个模块
                return 404, {"Content-Type": "text/html"}, b"<html>Cannot GET</html>"
            return 200, {}, recent_body(seen)
        if p == "/user/record":
            assert (q["uid"], q["type"]) == ("42", "1")
            return 200, {}, week_body(seen)
        if p == "/cloudsearch":
            return 200, {}, {"code": 200, "result": {"songs": [song(100)], "songCount": 1}}
        if p == "/lyric":
            return 200, {}, {"code": 200, "lrc": {"lyric": "[00:01.00]第一句\n[00:03.00]第二句"}}
        if p == "/song/url/v1":
            sid = q["id"]
            seen["url_calls"] = seen.get("url_calls", 0) + 1
            if sid == "200":
                return 200, {}, {"code": 200, "data": [{"id": 200, "url": None, "fee": 1, "code": 200}]}
            if sid == "300":
                return 200, {}, {"code": 200, "data": [{"id": 300, "url": None, "fee": 0, "code": 404}]}
            if sid == "400":
                return 200, {}, {"code": 200, "data": [{"id": 400, "url": "http://127.0.0.1:%d/evil" % cdn_port, "expi": 1200}]}
            if sid == "401":
                return 200, {}, {"code": 200, "data": [{"id": 401, "url": "http://m8.music.126.net/a.mp3", "expi": 1200}]}
            if sid == "402":
                return 200, {}, {"code": 200, "data": [{"id": 402, "url": "http://m7.music.126.net/t.mp3", "expi": 1200,
                                                        "freeTrialInfo": {"start": 0, "end": 30}}]}
            return 200, {}, {"code": 200, "data": [{"id": int(sid), "expi": 1200, "fee": 8,
                                                    "url": "http://%s:%d/%s.mp3?gen=%d" % (CDN_HOST, cdn_port, sid, seen["url_calls"])}]}
        return 404, {}, {"code": 404}
    return route


def cdn_route(seen):
    def route(req):
        seen.setdefault("cdn", []).append(req)
        if seen.get("expire_gen1") and req["q"].get("gen") == "1":
            return 403, {}, b"expired"
        if req["path"].endswith(".jpg"):
            return 200, {"Content-Type": "image/png"}, COVER_PNG
        rng = req["headers"].get("range")
        if rng == "bytes=0-4":
            return 206, {"Content-Type": "audio/mpeg", "Content-Range": "bytes 0-4/%d" % len(AUDIO)}, AUDIO[:5]
        return 200, {"Content-Type": "audio/mpeg", "Accept-Ranges": "bytes"}, AUDIO
    return route


@contextlib.contextmanager
def cdn_dns():
    """把 *.music.126.net 指到本机假 CDN，并当作公网地址；服务端取 CDN 不升级 https（只在这个上下文里）。"""
    real_gai = socket.getaddrinfo
    npx = "127.0.0.1,localhost,.music.126.net,music.126.net," + CDN_HOST + ",p1.music.126.net"

    def gai(h, *a, **k):
        return real_gai("127.0.0.1" if str(h).endswith("music.126.net") else h, *a, **k)
    pub = net.ip_public
    with patch.dict(os.environ, {"NO_PROXY": npx, "no_proxy": npx}), patch("socket.getaddrinfo", side_effect=gai), \
            patch.object(net, "ip_public", side_effect=lambda ip: True if ip == "127.0.0.1" else pub(ip)), \
            patch.object(netease, "CDN_HTTPS", False):                # 假 CDN 是明文 http
        yield


class NeteaseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = K.App()

    @classmethod
    def tearDownClass(cls):
        cls.app.close()
        # cookie 不外泄：所有响应体 + 响应头、所有打印
        for b in cls.app.bodies:
            assert b"COOKIE-SECRET" not in b and b"csrf-SECRET" not in b, b[:200]

    def setUp(self):
        K.reset_state()
        self.seen = {}
        self.cdn = K.Fake(cdn_route(self.seen))
        CDN["port"] = self.cdn.srv.server_address[1]
        self.api = K.Fake(ne_route(self.seen, CDN["port"]))
        self.logs = []
        self._p = patch("builtins.print", side_effect=lambda *a, **k: self.logs.append(" ".join(map(str, a))))
        self._p.start()

    def tearDown(self):
        self._p.stop()
        self.cdn.close()
        self.api.close()
        for line in self.logs:
            self.assertNotIn("COOKIE-SECRET", line)
            self.assertNotIn("csrf-SECRET", line)

    def add(self, **values):
        values = dict({"url": self.api.url}, **values)
        st, r = self.app.js("POST", "/api/settings/music/save", {"type": "netease", "name": "网易云", "values": values})
        self.assertEqual(st, 200, r)
        return r["id"]

    def login(self, sid):
        self.assertTrue(self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})[1]["ok"])
        self.seen["qr"] = 803
        st, r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})
        self.assertEqual(r["state"], "ok", r)

    def status(self, sid):
        return [s for s in self.app.js("GET", "/api/settings/music")[1]["sources"] if s["id"] == sid][0]["status"]

    def test_qr_login_states(self):
        sid = self.add()
        self.assertRegex(sid, r"^ne[0-9a-f]{6}$")
        self.assertEqual(self.status(sid), {"logged_in": False})
        st, r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})
        self.assertEqual(r["state"], "expired")                      # 没生成过二维码
        st, r = self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})
        self.assertEqual((st, r["img"]), (200, QR_IMG))
        self.assertNotIn("UNIKEY", json.dumps(r))                     # unikey 只在服务端
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "waiting")
        self.seen["qr"] = 802
        r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]
        self.assertEqual((r["state"], r["nickname"]), ("scanned", "小明"))
        self.seen["qr"] = 803
        r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]
        self.assertEqual((r["state"], r["nickname"], r["vip"]), ("ok", "测试用户", True))
        f = os.path.join(K.STATE, "data", "music", "netease.json")
        self.assertEqual(oct(os.stat(f).st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(open(f).read())[sid]["cookie"], COOKIE)
        st = self.status(sid)
        self.assertEqual((st["logged_in"], st["nickname"], st["vip"]), (True, "测试用户", True))
        self.assertNotIn("cookie", json.dumps(st))
        st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
        self.assertIn("已登录：测试用户", r["msg"])
        # 登出：删 cookie
        self.app.js("POST", "/api/settings/music/netease/logout", {"id": sid})
        self.assertNotIn(sid, json.loads(open(f).read()))
        self.assertEqual(self.status(sid), {"logged_in": False})

    def test_qr_expired(self):
        sid = self.add()
        self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})
        self.seen["qr"] = 800
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "expired")
        self.seen["qr"] = 803                                         # 过期后不能再用旧 key 登录
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "expired")
        self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})
        with patch.object(netease.time, "time", return_value=time.time() + netease.QR_TTL + 5):
            self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "expired")

    def test_library_requires_login_then_lists(self):
        sid = self.add(realip="116.25.0.10")
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(st, 401)
        self.assertIn("扫码", d["msg"])
        self.login(sid)
        st, d = self.app.js("GET", "/api/player/direct")
        caps = d["source"]["caps"]
        for c in ("playlists", "liked", "daily", "recent", "search", "lyrics"):
            self.assertIn(c, caps)
        self.assertNotIn("songs", caps)
        self.assertNotIn("sort", caps)
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(d["playlists"], [{"id": sid + ":7", "name": "跑步", "songCount": 2}])   # 「我喜欢的音乐」单列
        self.assertEqual([x["kind"] for x in d["special"]], ["liked", "daily", "recent"])
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:7" % sid)
        self.assertEqual(d["tracks"][0], {"id": sid + ":100", "title": "歌100", "artist": "歌手", "album": "专辑",
                                          "coverArt": sid + ":100", "duration": 200})
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_liked" % sid)
        self.assertEqual([t["id"] for t in d["tracks"]], [sid + ":100", sid + ":300"])
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_daily" % sid)
        self.assertEqual(d["tracks"][0]["id"], sid + ":555")
        st, d = self.app.js("GET", "/api/player/songs")
        self.assertEqual((d["tracks"], d["hint"]), ([], "输入关键词搜索"))
        st, d = self.app.js("GET", "/api/player/songs?query=%E6%AD%8C")
        self.assertEqual(d["tracks"][0]["id"], sid + ":100")
        st, hd, body = self.app.req("GET", "/api/player/lyrics?id=%s:100" % sid)
        self.assertEqual(body.decode(), "[00:01.00]第一句\n[00:03.00]第二句")
        with cdn_dns():
            st, hd, body = self.app.req("GET", "/api/player/cover?id=%s:100" % sid)
        self.assertEqual((st, body), (200, COVER_PNG))
        self.assertEqual(self.seen["cdn"][-1]["q"]["param"], "256y256")
        self.assertEqual(self.seen["realip"], {"116.25.0.10"})     # realIP 每次都透传

    def test_recent_proxy(self):
        """兼容服务模式：/record/recent/song；没有这个模块的老服务降级 /user/record?type=1。"""
        sid = self.add()
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual(st, 401)
        self.assertIn("扫码", d["msg"])
        self.assertNotIn("/record/recent/song", self.seen.get("calls", []))
        self.login(sid)
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, [t["id"] for t in d["tracks"]]), (200, [sid + ":900", sid + ":200", sid + ":100"]))
        self.seen["proxy_recent_missing"] = True
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, [t["id"] for t in d["tracks"]]), (200, [sid + ":321", sid + ":654"]))
        self.assertIn("/user/record", self.seen["calls"])
        self.seen["week_denied"] = True
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["msg"]), (502, "网易云接口出错"))                    # 两个都不行：报主接口的错

    def test_stream_refetch_and_skip(self):
        sid = self.add()
        self.login(sid)
        self.seen["expire_gen1"] = True
        with cdn_dns():
            # 第一次拿到的地址（gen=1）CDN 说过期 → 丢缓存重取（gen=2）
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid, headers={"Range": "bytes=0-4"})
            self.assertEqual((st, body), (206, AUDIO[:5]))
            self.assertEqual(self.seen["url_calls"], 2)
            for c in self.seen["cdn"]:
                self.assertNotIn("cookie", c["headers"])               # cookie 不发给 CDN
            # 缓存内不再取
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid)
            self.assertEqual((st, body, self.seen["url_calls"]), (200, AUDIO, 2))
            # 到期后重取
            with patch.object(netease.time, "time", return_value=time.time() + 1000):
                st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid)
            self.assertEqual((st, self.seen["url_calls"]), (200, 3))
        # 无版权 / VIP / 只能试听：明确的 unplayable，前端据此提示并跳下一首
        for tid, reason in (("200", "vip"), ("300", "copyright"), ("402", "vip")):
            st, d = self.app.js("GET", "/api/player/stream?id=%s:%s" % (sid, tid))
            self.assertEqual((st, d["code"], d["reason"]), (404, "unplayable", reason))
            self.assertEqual(d["msg"], "这首歌暂时放不了（版权/VIP）")
            st, d = self.app.js("GET", "/api/player/playable?id=%s:%s" % (sid, tid))
            self.assertEqual((d["playable"], d["reason"]), (False, reason))
        self.assertTrue(self.app.js("GET", "/api/player/playable?id=%s:100" % sid)[1]["playable"])

    def test_ssrf_on_returned_urls(self):
        sid = self.add()
        self.login(sid)
        st, d = self.app.js("GET", "/api/player/stream?id=%s:400" % sid)    # 本机别的端口：不是配置的主机，也不是 CDN
        self.assertEqual((st, d["code"]), (502, "blocked"))
        with patch.object(net, "_resolve", return_value=["10.1.2.3"]):
            st, d = self.app.js("GET", "/api/player/stream?id=%s:401" % sid)   # CDN 域名解析到内网
        self.assertEqual((st, d["code"]), (502, "blocked"))
        self.assertEqual([c for c in self.seen.get("cdn", []) if c["path"] == "/evil"], [])

    def test_direct_mode_redirects(self):
        sid = self.add(direct=True)
        self.login(sid)
        with cdn_dns():
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid)
        self.assertEqual(st, 302)
        self.assertTrue(hd["location"].startswith("https://%s:" % CDN_HOST), hd["location"])   # http 升级成 https，避免混合内容
        self.assertEqual(hd["referrer-policy"], "no-referrer")
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertFalse(d["direct"])                                   # 网易云直连靠 302，不给前端 Subsonic 令牌
        self.assertIn("direct", d["source"]["caps"])

    def test_delete_source_drops_cookie(self):
        sid = self.add()
        self.login(sid)
        self.app.js("POST", "/api/settings/music/delete", {"id": sid})
        f = os.path.join(K.STATE, "data", "music", "netease.json")
        self.assertNotIn(sid, json.loads(open(f).read()))
        self.assertIsNone(music.get(sid))



# ======================================================================== 内置直连
WKEY = "FixedWeapiKey123"            # 测试里固定 weapi 的随机密钥，假服务器才能解开（真实请求每次随机）
SET_COOKIES = [("Set-Cookie", "MUSIC_U=COOKIE-SECRET-0123456789; Max-Age=1296000; Expires=Tue, 15 Dec 2026 00:00:00 GMT; Path=/; HTTPOnly"),
               ("Set-Cookie", "__csrf=csrf-SECRET; Max-Age=1296010; Expires=Tue, 15 Dec 2026 00:00:10 GMT; Path=/"),
               ("Set-Cookie", "MUSIC_R_T=1; Max-Age=2147483647; Path=/api/clientlog; HTTPOnly")]
NCM_STYLE_COOKIE = ("MUSIC_R_T=1; Max-Age=2147483647; Expires=Tue, 19 Jan 2038 03:14:07 GMT; Path=/api/clientlog; HTTPOnly;;"
                    "MUSIC_U=COOKIE-SECRET-0123456789; Max-Age=1296000; Expires=Tue, 15 Dec 2026 00:00:00 GMT; Path=/; HTTPOnly;;"
                    "__csrf=csrf-SECRET; Max-Age=1296010; Expires=Tue, 15 Dec 2026 00:00:10 GMT; Path=/;")


def _cookies(header):
    out = {}
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k:
            out[urllib.parse.unquote(k)] = urllib.parse.unquote(v)
    return out


def official_route(seen, kind):
    """假的 music.163.com（kind=web，只认 /weapi/）和 interface.music.163.com（kind=eapi，只认 /eapi/）。"""
    def route(req):
        p, form, h = req["path"], req["form"], req["headers"]
        ck = _cookies(h.get("cookie"))
        if p.startswith("/weapi/"):
            assert kind == "web", p
            assert form["encSecKey"] == C.rsa_nopad_hex(WKEY[::-1].encode()), "encSecKey"
            data = json.loads(C.weapi_decrypt(form["params"], WKEY))
            api = "/api/" + p[len("/weapi/"):]
            assert data.pop("csrf_token") == ck.get("__csrf", ""), "csrf_token"
            assert h.get("referer") == netease.HOSTS["web"] and "Chrome/" in h.get("user-agent", ""), "weapi headers"
            assert ck.get("os") == "pc" and re.fullmatch(r"[0-9A-F]{52}", ck.get("deviceId", "")), "weapi cookie"
        elif p.startswith("/eapi/"):
            assert kind == "eapi", p
            api, text, ok = C.eapi_decrypt_request(form["params"])
            assert ok and api == "/api/" + p[len("/eapi/"):], "eapi digest/path"
            data = json.loads(text)
            hdr = data.pop("header")
            assert data.pop("e_r") is False
            assert hdr["os"] == "pc" and hdr["deviceId"] == ck.get("deviceId") and hdr.get("MUSIC_U") == ck.get("MUSIC_U"), "eapi header"
            assert hdr["__csrf"] == ck.get("__csrf") and "NeteaseMusicDesktop" in h.get("user-agent", ""), "eapi cookie/UA"
        else:
            return 404, {}, b"not found"
        seen.setdefault("reqs", []).append({"kind": kind, "api": api, "data": data, "cookie": ck, "headers": h})
        force = seen.get("force", {}).get(api)
        if force:
            return force
        return official_api(seen, api, data, ck)
    return route


def official_api(seen, api, data, ck):
    if api == "/api/login/qrcode/unikey":
        assert data == {"type": 3}
        return 200, {}, {"code": 200, "unikey": "UNIKEY-1"}
    if api == "/api/login/qrcode/client/login":
        assert data == {"key": "UNIKEY-1", "type": 3}
        st = seen.get("qr", 801)
        if st == 803:
            return 200, SET_COOKIES, {"code": 803, "message": "授权登陆成功"}
        if st == 802:
            return 200, {}, {"code": 802, "message": "待确认", "nickname": "小明"}
        return 200, {}, {"code": st}
    if api == "/api/song/enhance/player/url/v1":                       # 匿名也能取（免费歌）
        sid = data["ids"].strip("[]")
        assert data["level"] in ("exhigh", "lossless") and data["encodeType"] == "flac"
        seen["url_calls"] = seen.get("url_calls", 0) + 1
        if sid == "200":
            return 200, {}, {"code": 200, "data": [{"id": 200, "url": None, "fee": 1, "code": 200}]}
        if sid == "300":
            return 200, {}, {"code": 200, "data": [{"id": 300, "url": None, "fee": 0, "code": 404}]}
        if sid == "402":
            return 200, {}, {"code": 200, "data": [{"id": 402, "url": "http://m7.music.126.net/t.mp3", "expi": 1200,
                                                    "freeTrialInfo": {"start": 0, "end": 30}}]}
        return 200, {}, {"code": 200, "data": [{"id": int(sid), "expi": 1200, "fee": 8,
                                                "url": "http://%s:%d/%s.mp3?gen=%d" % (CDN_HOST, CDN["port"], sid, seen["url_calls"])}]}
    if api == "/api/cloudsearch/pc":
        assert data["type"] == 1 and data["limit"] == 100 and data["total"] is True
        seen["search"] = data["s"]
        return 200, {}, {"code": 200, "result": {"songs": [song(100)], "songCount": 1}}
    if api == "/api/song/lyric":
        assert data["lv"] == -1 and data["tv"] == -1
        return 200, {}, {"code": 200, "lrc": {"lyric": "[00:01.00]第一句\r\n[00:03.00]第二句"}}
    if api == "/api/v3/song/detail":
        ids = [x["id"] for x in json.loads(data["c"])]
        seen.setdefault("detail_batches", []).append(len(ids))
        return 200, {}, {"code": 200, "songs": [song(int(i)) for i in ids]}
    if ck.get("MUSIC_U") != "COOKIE-SECRET-0123456789":
        return 200, {}, {"code": 301, "msg": "需要登录"}
    if api == "/api/w/nuser/account/get":
        return 200, {}, {"code": 200, "account": {"id": 42, "vipType": 11},
                         "profile": {"userId": 42, "nickname": "测试用户", "vipType": 11,
                                     "avatarUrl": "http://p1.music.126.net:%d/a.jpg" % CDN["port"]}}
    if api == "/api/logout":
        seen["logout"] = True
        return 200, {}, {"code": 200}
    if api == "/api/user/playlist":
        assert data["uid"] == "42" and data["limit"] == 1000
        return 200, {}, {"code": 200, "playlist": [{"id": 1, "name": "测试用户喜欢的音乐", "specialType": 5, "trackCount": 9},
                                                   {"id": 7, "name": "跑步", "trackCount": 2},
                                                   {"id": 9, "name": "大歌单", "trackCount": 450}]}
    if api == "/api/v6/playlist/detail":
        assert data["n"] == 0
        ids = [100, 200] if data["id"] == "7" else list(range(1000, 1450))
        return 200, {}, {"code": 200, "playlist": {"id": int(data["id"]), "trackIds": [{"id": i} for i in ids]}}
    if api == "/api/song/like/get":
        assert data["uid"] == "42"
        return 200, {}, {"code": 200, "ids": [100, 300], "checkPoint": 1}
    if api == "/api/v3/discovery/recommend/songs":
        return 200, {}, {"code": 200, "data": {"dailySongs": [song(555)]}}
    if api == "/api/play-record/song/list":
        assert data == {"limit": 100}, data
        return 200, {}, recent_body(seen)
    if api == "/api/v1/play/record":
        assert data == {"uid": "42", "type": 1}, data
        return 200, {}, week_body(seen)
    return 200, {}, {"code": 404, "msg": "no such api"}


def recent_body(seen):
    """官方 play-record/song/list 的样子：data.list[].data 是歌曲，新的在前；混一条非歌曲、一条重复。"""
    if seen.get("recent_empty"):
        return {"code": 200, "data": {"total": 0, "list": []}, "message": ""}
    rows = [{"resourceId": str(i), "playTime": 1764460000000 - n, "resourceType": "SONG", "data": song(i), "banned": False}
            for n, i in enumerate((900, 200, 100))]
    rows.insert(1, {"resourceId": "77", "resourceType": "VOICE", "data": {"id": 77, "name": "播客"}})
    rows.append({"resourceId": "900", "resourceType": "SONG", "data": song(900)})
    return {"code": 200, "data": {"total": len(rows), "list": rows}, "message": ""}


def week_body(seen):
    """user_record type=1：weekData[].song（最近一周听歌排行）。"""
    if seen.get("week_denied"):
        return {"code": -2, "msg": "无权限访问"}
    return {"code": 200, "weekData": [{"playCount": 5, "score": 100, "song": song(321)}, {"playCount": 2, "score": 40, "song": song(654)}]}


class NeteaseBuiltinTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = K.App()

    @classmethod
    def tearDownClass(cls):
        cls.app.close()
        for b in cls.app.bodies:
            assert b"COOKIE-SECRET" not in b and b"csrf-SECRET" not in b and b"UNIKEY" not in b, b[:200]

    def setUp(self):
        K.reset_state()
        self.seen = {}
        self.cdn = K.Fake(cdn_route(self.seen))
        CDN["port"] = self.cdn.srv.server_address[1]
        self.web = K.Fake(official_route(self.seen, "web"))
        self.eapi = K.Fake(official_route(self.seen, "eapi"))
        self.patches = [patch.dict(netease.HOSTS, {"web": self.web.url, "eapi": self.eapi.url}),
                        patch.object(C, "random_key", return_value=WKEY)]
        for p in self.patches:
            p.start()
        self.logs = []
        self._p = patch("builtins.print", side_effect=lambda *a, **k: self.logs.append(" ".join(map(str, a))))
        self._p.start()

    def tearDown(self):
        self._p.stop()
        for p in self.patches:
            p.stop()
        for f in (self.cdn, self.web, self.eapi):
            self.assertEqual(f.srv.errors, [])          # 假服务器里的协议断言（加密、头、cookie）全部通过
            f.close()
        for line in self.logs:
            self.assertNotIn("COOKIE-SECRET", line)
            self.assertNotIn("csrf-SECRET", line)

    def add(self, status=200, **values):
        st, r = self.app.js("POST", "/api/settings/music/save", {"type": "netease", "name": "网易云", "values": values})
        self.assertEqual(st, status, r)
        return r.get("id") if st == 200 else r

    def entry(self, sid):
        return [s for s in self.app.js("GET", "/api/settings/music")[1]["sources"] if s["id"] == sid][0]

    def login(self, sid):
        self.assertTrue(self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})[1]["ok"])
        self.seen["qr"] = 803
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "ok")

    def reqs(self, api=None):
        return [r for r in self.seen.get("reqs", []) if api is None or r["api"] == api]

    def test_default_mode_and_qr_login(self):
        sid = self.add()                                              # 什么都不填 = 内置直连
        e = self.entry(sid)
        self.assertEqual((e["values"]["mode"], e["values"]["url"], e["configured"]), ("builtin", "", True))
        self.assertEqual(e["type_label"], "网易云音乐")
        st, r = self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})
        self.assertEqual(st, 200)
        self.assertTrue(r["img"].startswith("data:image/png;base64,"))
        self.assertNotIn("url", r)                                     # 只给图片；unikey 不进 JSON（tearDownClass 也查）
        try:
            import cv2
            import numpy as np
            img = cv2.imdecode(np.frombuffer(base64.b64decode(r["img"].split(",", 1)[1]), np.uint8), cv2.IMREAD_GRAYSCALE)
            self.assertEqual(cv2.QRCodeDetector().detectAndDecode(img)[0], "https://music.163.com/login?codekey=UNIKEY-1")
        except ImportError:
            pass
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "waiting")
        self.seen["qr"] = 802
        r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]
        self.assertEqual((r["state"], r["nickname"]), ("scanned", "小明"))
        self.seen["qr"] = 803
        r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]
        self.assertEqual((r["state"], r["nickname"], r["vip"]), ("ok", "测试用户", True))
        f = os.path.join(K.STATE, "data", "music", "netease.json")
        self.assertEqual(oct(os.stat(f).st_mode & 0o777), "0o600")
        saved = json.loads(open(f).read())[sid]
        self.assertEqual(netease.cookie_dict(saved["cookie"]),
                         {"MUSIC_U": "COOKIE-SECRET-0123456789", "__csrf": "csrf-SECRET", "MUSIC_R_T": "1"})
        self.assertNotIn("Max-Age", saved["cookie"])
        self.assertRegex(saved["device"], r"^[0-9A-F]{52}$")
        self.assertEqual((saved["uid"], saved["nickname"]), ("42", "测试用户"))
        st = self.entry(sid)["status"]
        self.assertEqual((st["logged_in"], st["nickname"], st["vip"]), (True, "测试用户", True))
        r = self.app.js("POST", "/api/settings/music/test", {"id": sid})[1]
        self.assertTrue(r["ok"])
        self.assertIn("内置直连", r["msg"])
        self.assertIn("已登录：测试用户", r["msg"])
        # 同一个设备号贯穿登录前后
        self.assertEqual({q["cookie"]["deviceId"] for q in self.reqs()}, {saved["device"]})
        self.app.js("POST", "/api/settings/music/netease/logout", {"id": sid})
        self.assertTrue(self.seen.get("logout"))
        self.assertNotIn(sid, json.loads(open(f).read()))
        self.assertEqual(self.entry(sid)["status"], {"logged_in": False})

    def test_qr_expired(self):
        sid = self.add()
        self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})
        self.seen["qr"] = 800
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "expired")
        self.seen["qr"] = 803
        self.assertEqual(self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})[1]["state"], "expired")
        self.assertIsNone(netease._session(sid))

    def test_803_without_music_u(self):
        sid = self.add()
        self.app.js("POST", "/api/settings/music/netease/qr", {"id": sid})
        self.seen["force"] = {"/api/login/qrcode/client/login": (200, [("Set-Cookie", "NMTID=x; Path=/")], {"code": 803})}
        st, r = self.app.js("POST", "/api/settings/music/netease/check", {"id": sid})
        self.assertEqual((st, r["ok"], r["msg"]), (502, False, "登录成功但没拿到凭据"))
        self.assertIsNone(netease._session(sid))

    def test_library_and_request_shape(self):
        sid = self.add(realip="116.25.0.10")
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual((st, "扫码" in d["msg"]), (401, True))
        self.login(sid)
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(d["playlists"], [{"id": sid + ":7", "name": "跑步", "songCount": 2},
                                          {"id": sid + ":9", "name": "大歌单", "songCount": 450}])
        self.assertEqual([x["kind"] for x in d["special"]], ["liked", "daily", "recent"])
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:7" % sid)
        self.assertEqual(d["tracks"][0], {"id": sid + ":100", "title": "歌100", "artist": "歌手", "album": "专辑",
                                          "coverArt": sid + ":100", "duration": 200})
        self.seen["detail_batches"] = []
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:9" % sid)
        self.assertEqual((len(d["tracks"]), self.seen["detail_batches"]), (450, [200, 200, 50]))    # song/detail 每批 200
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_liked" % sid)
        self.assertEqual([t["id"] for t in d["tracks"]], [sid + ":100", sid + ":300"])
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_daily" % sid)
        self.assertEqual(d["tracks"][0]["id"], sid + ":555")
        st, d = self.app.js("GET", "/api/player/songs?query=" + urllib.parse.quote("晴天 周杰伦"))
        self.assertEqual((d["tracks"][0]["id"], self.seen["search"]), (sid + ":100", "晴天 周杰伦"))
        st, hd, body = self.app.req("GET", "/api/player/lyrics?id=%s:100" % sid)
        self.assertEqual(body.decode(), "[00:01.00]第一句\n[00:03.00]第二句")
        with cdn_dns():
            st, hd, body = self.app.req("GET", "/api/player/cover?id=%s:100" % sid)
            self.assertEqual((st, body), (200, COVER_PNG))
            st, hd, body = self.app.req("GET", "/api/settings/music/netease/avatar?id=%s" % sid)    # 头像经服务端代理
            self.assertEqual((st, body, self.seen["cdn"][-1]["path"]), (200, COVER_PNG, "/a.jpg"))
        # 请求构造：weapi 只去 music.163.com、eapi 只去 interface（假服务器里已断言），realIP 每次都带，cookie 每次都带
        kinds = {(r["kind"], r["api"]) for r in self.reqs()}
        for want in (("web", "/api/user/playlist"), ("eapi", "/api/v6/playlist/detail"), ("web", "/api/v3/song/detail"),
                     ("eapi", "/api/song/like/get"), ("web", "/api/v3/discovery/recommend/songs"),
                     ("eapi", "/api/cloudsearch/pc"), ("eapi", "/api/song/lyric"), ("web", "/api/w/nuser/account/get")):
            self.assertIn(want, kinds)
        for r in self.reqs():
            self.assertEqual((r["headers"].get("x-real-ip"), r["headers"].get("x-forwarded-for")),
                             ("116.25.0.10", "116.25.0.10"))
        for r in self.reqs():
            if r["api"] not in ("/api/login/qrcode/unikey", "/api/login/qrcode/client/login"):
                self.assertEqual(r["cookie"].get("MUSIC_U"), "COOKIE-SECRET-0123456789", r["api"])
        self.assertEqual([c for c in self.seen["cdn"] if "cookie" in c["headers"]], [])   # cookie 不发给 CDN

    def test_recent(self):
        """最近播放：weapi /api/play-record/song/list {limit:100}（假服务器解密后核对参数），解析 data.list[].data，
        跳过非歌曲、去重、保持新的在前；没登录 / 登录失效给中文提示引导扫码；空列表；主接口出错降级 v1/play/record type=1。"""
        sid = self.add()
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["code"], d["msg"]), (401, "auth", "网易云还没登录（设置 → 音乐源 → 扫码登录）"))
        self.assertEqual(self.reqs("/api/play-record/song/list"), [])                  # 没登录不去请求
        self.login(sid)
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(d["special"][2], {"id": sid + ":_recent", "name": "最近播放", "kind": "recent"})
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual(st, 200, d)
        self.assertEqual([t["id"] for t in d["tracks"]], [sid + ":900", sid + ":200", sid + ":100"])
        self.assertEqual(d["tracks"][0], {"id": sid + ":900", "title": "歌900", "artist": "歌手", "album": "专辑",
                                          "coverArt": sid + ":900", "duration": 200})
        r = self.reqs("/api/play-record/song/list")[-1]
        self.assertEqual((r["kind"], r["data"], r["cookie"]["MUSIC_U"]), ("web", {"limit": 100}, "COOKIE-SECRET-0123456789"))
        self.assertEqual(self.reqs("/api/v1/play/record"), [])
        # 列表里的 VIP 歌：和其他列表一样，播放时才报 unplayable
        st, d = self.app.js("GET", "/api/player/stream?id=%s:200" % sid)
        self.assertEqual((st, d["code"], d["reason"]), (404, "unplayable", "vip"))
        # 空列表
        self.seen["recent_empty"] = True
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["tracks"]), (200, []))
        self.assertEqual(self.reqs("/api/v1/play/record"), [])                         # 空是真的空，不降级
        self.seen["recent_empty"] = False
        # 主接口出错 / 格式变了 → 降级最近一周听歌排行
        for bad in ((200, {}, {"code": 400}), (200, {}, {"code": 200, "data": None}), (500, {}, b"<html>x</html>")):
            self.seen["force"] = {"/api/play-record/song/list": bad}
            st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
            self.assertEqual((st, [t["id"] for t in d["tracks"]]), (200, [sid + ":321", sid + ":654"]), bad)
        self.assertEqual(self.reqs("/api/v1/play/record")[-1]["data"], {"uid": "42", "type": 1})
        self.assertTrue(any("改用最近一周听歌排行" in line for line in self.logs))
        # 两个都不行：报主接口的错
        self.seen["force"] = {"/api/play-record/song/list": (200, {}, {"code": 400})}
        self.seen["week_denied"] = True
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["msg"]), (502, "网易云接口出错（代码 400）"))
        self.seen["force"] = {"/api/play-record/song/list": (200, {}, {"code": 200, "data": {}})}
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["msg"]), (502, "网易云最近播放返回格式不对"))
        # 301：登录失效，不降级
        self.seen["week_denied"] = False
        n = len(self.reqs("/api/v1/play/record"))
        self.seen["force"] = {"/api/play-record/song/list": (200, {}, {"code": 301})}
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["msg"]), (401, "网易云登录已失效，请重新扫码"))
        self.assertEqual(len(self.reqs("/api/v1/play/record")), n)
        # 官方对失效 cookie 回「code 200 + account null」：账号接口先拦住，提示扫码
        self.seen["force"] = {"/api/w/nuser/account/get": (200, {}, {"code": 200, "account": None, "profile": None})}
        netease._status.clear()
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual(st, 401)
        self.assertIn("扫码", d["msg"])
        # Agent 只读能力
        self.seen["force"] = {}
        netease._status.clear()
        from wbcore.plugins import capabilities as caps
        code, out = caps.call("agent:a1", "music.recent", {"limit": 2})
        self.assertEqual((code, [t["id"] for t in out["tracks"]], out["total"]), (200, [sid + ":900", sid + ":200"], 3))
        self.assertNotIn("COOKIE", json.dumps(out))

    def test_stream_refetch_unplayable_direct(self):
        sid = self.add(direct=False)
        with cdn_dns():
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid)     # 没登录也能放免费歌
            self.assertEqual((st, body), (200, AUDIO))
        self.login(sid)
        netease._urls.clear()
        self.seen["url_calls"] = 0
        self.seen["expire_gen1"] = True
        with cdn_dns():
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid, headers={"Range": "bytes=0-4"})
            self.assertEqual((st, body, self.seen["url_calls"]), (206, AUDIO[:5], 2))   # gen=1 被 CDN 403 → 重取
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid)
            self.assertEqual((st, self.seen["url_calls"]), (200, 2))
            with patch.object(netease.time, "time", return_value=time.time() + 1000):
                st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid)
            self.assertEqual((st, self.seen["url_calls"]), (200, 3))
        url_reqs = self.reqs("/api/song/enhance/player/url/v1")
        self.assertEqual(url_reqs[-1]["cookie"].get("MUSIC_U"), "COOKIE-SECRET-0123456789")    # 登录后带 cookie（VIP 歌）
        for tid, reason in (("200", "vip"), ("300", "copyright"), ("402", "vip")):
            st, d = self.app.js("GET", "/api/player/stream?id=%s:%s" % (sid, tid))
            self.assertEqual((st, d["code"], d["reason"], d["msg"]), (404, "unplayable", reason, "这首歌暂时放不了（版权/VIP）"))
        # 直连：302 到 https 的 CDN 地址
        self.add(status=200, **{"mode": "builtin", "direct": True}) and None
        sid2 = [s["id"] for s in self.app.js("GET", "/api/settings/music")[1]["sources"] if s["id"] != sid][0]
        with cdn_dns():
            st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:100" % sid2)
        self.assertEqual(st, 302)
        self.assertTrue(hd["location"].startswith("https://%s:" % CDN_HOST), hd["location"])

    def test_ssrf_on_returned_urls(self):
        sid = self.add()
        self.seen["force"] = {"/api/song/enhance/player/url/v1": (200, {}, {"code": 200, "data": [
            {"id": 1, "url": "http://127.0.0.1:%d/evil" % CDN["port"], "expi": 1200}]})}
        st, d = self.app.js("GET", "/api/player/stream?id=%s:1" % sid)
        self.assertEqual((st, d["code"]), (502, "blocked"))
        self.assertEqual(self.seen.get("cdn", []), [])
        # 官方域名是常量：保存时填的地址（哪怕指向内网）在内置模式下不会被请求
        sid2 = self.add(mode="builtin", url="http://10.0.0.1:3000")
        self.assertEqual(self.entry(sid2)["values"]["mode"], "builtin")
        self.app.js("POST", "/api/settings/music/test", {"id": sid2})
        self.assertTrue(all(r["kind"] in ("web", "eapi") for r in self.reqs()))

    def test_error_mapping(self):
        sid = self.add()
        self.login(sid)
        cases = [
            ("/api/user/playlist", (200, {}, {"code": 301}), 401, "网易云登录已失效，请重新扫码"),
            ("/api/user/playlist", (200, {}, {"abroad": True, "result": "abcdef"}), 502, "realIP"),
            ("/api/user/playlist", (200, {}, {"code": 460, "message": "Cheating"}), 502, "realIP"),
            ("/api/user/playlist", (200, {}, {"code": -462, "data": {"url": "https://x"}}), 502, "安全验证"),
            ("/api/user/playlist", (200, {}, {"code": 405}), 502, "太频繁"),
            ("/api/user/playlist", (200, {}, {"code": 400}), 502, "网易云接口出错（代码 400）"),
            ("/api/user/playlist", (500, {}, b"<html>oops</html>"), 502, "网易云接口出错（HTTP 500）"),
            ("/api/user/playlist", (200, {}, b"not json"), 502, "返回格式不对"),
        ]
        for api, resp, status, msg in cases:
            netease._status.clear()
            self.seen["force"] = {api: resp}
            st, d = self.app.js("GET", "/api/player/playlists")
            self.assertEqual(st, status, (resp, d))
            self.assertIn(msg, d["msg"])
            for bad in ("127.0.0.1", str(self.web.srv.server_address[1]), "COOKIE", "music.163.com"):
                self.assertNotIn(bad, d["msg"])
        # 账号接口 301：显示「已失效」
        self.seen["force"] = {"/api/w/nuser/account/get": (200, {}, {"code": 301})}
        netease._status.clear()
        self.assertEqual(self.entry(sid)["status"], {"logged_in": False, "expired": True})
        # 网络不通：状态退回登录时记下的资料；接口报「连不上网易云」
        self.seen["force"] = {}
        netease._status.clear()
        port = self.eapi.srv.server_address[1]
        self.eapi.close()
        self.eapi = K.Fake(official_route(self.seen, "eapi"))
        with patch.dict(netease.HOSTS, {"eapi": "http://127.0.0.1:%d" % port}):
            st, d = self.app.js("GET", "/api/player/songs?query=x")
        self.assertEqual((st, d["msg"]), (502, "连不上网易云，请检查服务器网络"))
        self.assertTrue(any("连不上网易云" in line for line in self.logs))

    def test_old_config_and_switch_mode_keep_login(self):
        """升级前的网易云源（没有 mode、有兼容服务地址）照旧走兼容服务；改成内置后不用重新扫码。"""
        seen_proxy = {}

        def proxy_route(req):
            seen_proxy.setdefault("cookies", []).append(req["form"].get("cookie"))
            if req["path"] == "/login/status":
                return 200, {}, {"data": {"code": 200, "account": {"id": 42}, "profile": {"userId": 42, "nickname": "老用户"}}}
            return 200, {}, {"code": 200, "unikey": "K"}
        proxy = K.Fake(proxy_route)
        try:
            sid = "ne1a2b3c"
            os.makedirs(os.path.join(K.STATE, "data", "music"), exist_ok=True)
            with open(music.sources_file(), "w") as f:
                json.dump({"version": 1, "active": sid, "sources": [{"id": sid, "type": "netease", "name": "网易云",
                                                                    "url": proxy.url, "realip": "", "level": "", "direct": False}]}, f)
            nf = os.path.join(K.STATE, "data", "music", "netease.json")
            with open(nf, "w") as f:
                json.dump({sid: {"cookie": NCM_STYLE_COOKIE, "at": 1, "uid": "42", "nickname": "老用户"}}, f)
            e = self.entry(sid)
            self.assertEqual((e["values"]["mode"], e["values"]["url"], e["configured"]), ("proxy", proxy.url, True))
            self.assertEqual(e["status"]["nickname"], "老用户")
            self.assertEqual(seen_proxy["cookies"][-1], NCM_STYLE_COOKIE)           # 兼容服务拿到的还是原样 cookie
            self.assertEqual(self.reqs(), [])
            # 改成内置：cookie 不动，直接用
            st, r = self.app.js("POST", "/api/settings/music/save",
                                {"id": sid, "name": "网易云", "values": {"mode": "builtin", "url": proxy.url}})
            self.assertEqual((st, r["ok"]), (200, True))
            self.assertEqual(json.loads(open(nf).read())[sid]["cookie"], NCM_STYLE_COOKIE)
            e = self.entry(sid)
            saved = json.loads(open(nf).read())[sid]
            self.assertEqual((saved["cookie"], saved["nickname"]), (NCM_STYLE_COOKIE, "老用户"))   # 原有数据都在
            self.assertRegex(saved["device"], r"^[0-9A-F]{52}$")                                 # 补存了设备号
            self.assertEqual((e["values"]["mode"], e["status"]["logged_in"], e["status"]["nickname"]), ("builtin", True, "测试用户"))
            ck = self.reqs("/api/w/nuser/account/get")[-1]["cookie"]
            self.assertEqual((ck["MUSIC_U"], ck["__csrf"]), ("COOKIE-SECRET-0123456789", "csrf-SECRET"))
            self.assertFalse({"Max-Age", "Path", "Expires", "HTTPOnly"} & set(ck))
            st, d = self.app.js("GET", "/api/player/playlists")
            self.assertEqual(st, 200)
            # 再切回兼容服务
            n = len(seen_proxy["cookies"])
            self.app.js("POST", "/api/settings/music/save", {"id": sid, "name": "网易云", "values": {"mode": "proxy", "url": proxy.url}})
            self.assertEqual(self.entry(sid)["status"]["nickname"], "老用户")
            self.assertGreater(len(seen_proxy["cookies"]), n)
        finally:
            proxy.close()

    def test_save_validation_and_security(self):
        r = self.add(status=400, mode="proxy")
        self.assertIn("服务地址", r["msg"])
        self.add(status=400, mode="weird")
        self.add(status=400, realip="1.2.3")
        sid = self.add(url="http://127.0.0.1:3000")                     # 老调用方只给地址：按兼容服务
        self.assertEqual(self.entry(sid)["values"]["mode"], "proxy")
        types = {t["type"]: t for t in self.app.js("GET", "/api/settings/music")[1]["types"]}
        keys = [f["key"] for f in types["netease"]["fields"]]
        self.assertEqual(keys[:2], ["mode", "url"])
        url_f = [f for f in types["netease"]["fields"] if f["key"] == "url"][0]
        self.assertEqual((url_f.get("required"), url_f["show_if"]), (None, {"mode": "proxy"}))
        for path in ("/api/settings/music/netease/qr", "/api/settings/music/netease/check", "/api/settings/music/netease/logout"):
            self.assertEqual(self.app.js("POST", path, {"id": sid}, xwb=False)[0], 403)
            self.assertEqual(self.app.js("POST", path, {"id": sid}, headers={"Origin": "http://evil.example"})[0], 403)
            self.assertIn(self.app.js("POST", path, {"id": sid}, auth=False)[0], (401, 403))
        self.assertEqual(self.reqs(), [])

    def test_build_request_unit(self):
        src = netease.NeteaseSource("ne000001", {"type": "netease", "realip": "1.2.3.4"})
        sess = {"cookie": "MUSIC_U=abc; __csrf=tok", "device": "D" * 52}
        req = src.build_request("weapi", "/api/user/playlist", {"uid": "1"}, sess)
        self.assertEqual(req.full_url, self.web.url + "/weapi/user/playlist")
        form = dict(urllib.parse.parse_qsl(req.data.decode()))
        self.assertEqual(json.loads(C.weapi_decrypt(form["params"], WKEY)), {"uid": "1", "csrf_token": "tok"})
        hd = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual((hd["x-real-ip"], hd["referer"]), ("1.2.3.4", self.web.url))
        self.assertIn("MUSIC_U=abc", hd["cookie"])
        req = src.build_request("eapi", "/api/song/lyric", {"id": "5"}, None)          # 没登录：不带 MUSIC_U
        self.assertEqual(req.full_url, self.eapi.url + "/eapi/song/lyric")
        path, text, ok = C.eapi_decrypt_request(dict(urllib.parse.parse_qsl(req.data.decode()))["params"])
        data = json.loads(text)
        self.assertEqual((path, ok, data["id"], data["e_r"]), ("/api/song/lyric", True, "5", False))
        self.assertNotIn("MUSIC_U", data["header"])
        self.assertEqual(data["header"]["deviceId"], src._device(None))
        with self.assertRaises(ValueError):
            src.build_request("linuxapi", "/api/x", {}, None)

    def test_cdn_https_upgrade(self):
        src = netease.NeteaseSource("ne000002", {"type": "netease"})
        self.seen["force"] = {"/api/song/enhance/player/url/v1": (200, {}, {"code": 200, "data": [
            {"id": 7, "url": "http://m7.music.126.net/a/b.mp3?x=1", "expi": 1200}]})}
        with patch.object(net, "_resolve", return_value=["59.111.1.1"]):
            st = src.stream("7")
        self.assertEqual((st.url, st.direct_url), ("https://m7.music.126.net/a/b.mp3?x=1", None))
        pol = netease.NeteaseSource("ne000003", {"type": "netease", "mode": "proxy", "url": "http://10.0.0.5:3000"})._cdn_policy()
        self.assertEqual(netease.NeteaseSource._https("http://10.0.0.5:3000/x.mp3", pol), "http://10.0.0.5:3000/x.mp3")

    def test_cookie_dict(self):
        self.assertEqual(netease.cookie_dict(NCM_STYLE_COOKIE),
                         {"MUSIC_R_T": "1", "MUSIC_U": "COOKIE-SECRET-0123456789", "__csrf": "csrf-SECRET"})
        self.assertEqual(netease.cookie_dict([v for _, v in SET_COOKIES])["__csrf"], "csrf-SECRET")
        self.assertEqual(netease.cookie_dict("a=1; bad name=2; c=x=y; ; =z; Path=/; d"), {"a": "1", "c": "x=y"})
        self.assertEqual(netease.cookie_dict(["e=1\r\nX: y"]), {})


@unittest.skipUnless(os.environ.get("WB_NETEASE_LIVE") == "1", "设 WB_NETEASE_LIVE=1 才真的请求网易云")
class NeteaseLiveTest(unittest.TestCase):
    """真实匿名请求（不登录）：验证加密和接口确实可用。海外机器可再设 WB_NETEASE_REALIP=中国大陆 IP。"""

    def setUp(self):
        K.reset_state()
        self.src = netease.NeteaseSource("ne11ve00", {"type": "netease", "realip": os.environ.get("WB_NETEASE_REALIP", "")})

    def test_qr_key_and_image(self):
        r = self.src.qr_start()
        self.assertTrue(r["img"].startswith("data:image/png;base64,"))
        self.assertEqual(self.src.qr_check()["state"], "waiting")       # 801 等待扫码

    def test_recent_anonymous(self):
        """没登录（不带 cookie）/ 假 cookie：官方回「code 200 + 空列表」或 account null，不报 301，
        这里必须映射成「还没登录，请扫码」，而不是给用户一个空的最近播放。"""
        with self.assertRaises(netease.MusicError) as cm:
            self.src.recent()
        self.assertEqual((cm.exception.code, cm.exception.status), ("auth", 401))
        self.assertIn("扫码", cm.exception.msg)
        r = self.src._direct("weapi", "/api/play-record/song/list", {"limit": 100}, auth=False)   # 匿名直接请求
        self.assertEqual((r["code"], (r.get("data") or {}).get("list")), (200, []))
        netease._store(self.src.sid, {"cookie": "MUSIC_U=" + "0" * 64 + "; __csrf=" + "0" * 32, "device": "A" * 52})
        try:
            with self.assertRaises(netease.MusicError) as cm:
                self.src.recent()
            self.assertEqual(cm.exception.code, "auth")
            self.assertIn("扫码", cm.exception.msg)
        finally:
            netease._store(self.src.sid, None)

    def test_search_lyric_url(self):
        tracks, more = self.src.songs("晴天 周杰伦", 0, "default")
        self.assertTrue(tracks and tracks[0]["title"], tracks[:1])
        lrc = self.src.lyrics("186016")                                   # 晴天
        self.assertIn("[00:", lrc)
        if os.environ.get("WB_NETEASE_REALIP"):
            st = self.src.stream("33894312")                              # 免费歌
            self.assertRegex(st.url, r"^https?://[a-z0-9.]+\.music\.126\.net/")


if __name__ == "__main__":
    unittest.main()
