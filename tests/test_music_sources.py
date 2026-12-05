"""音乐源：Subsonic 兼容 provider（Navidrome 样例、Gonic 差异、LDAP 降级明文、认证失败）、旧 navidrome.json 接管、
切源后队列隔离、SSRF（内网地址、跳转到内网、跨主机跳转去认证头）。全部用本地假服务器，不联网。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
from tests import music_testkit as K  # noqa: I001  必须先导入（设临时状态目录）

import hashlib
import json
import os
import unittest
from unittest.mock import patch

from wbcore import music, player
from wbcore.music import net

PW = "pw-SECRET-123"
AUDIO = bytes(range(256)) * 4


def subsonic_route(kind, seen):
    """kind: navidrome / gonic / ldap。"""
    def ok(extra):
        root = {"status": "ok", "version": "1.16.1"}
        if kind == "navidrome":
            root.update(type="navidrome", serverVersion="0.53.3", openSubsonic=True)
        elif kind == "gonic":
            root.update(type="gonic", serverVersion="0.16.4", version="1.15.0")
        root.update(extra)
        return 200, {}, {"subsonic-response": root}

    def fail(code, msg="x"):
        return 200, {}, {"subsonic-response": {"status": "failed", "version": "1.16.1", "error": {"code": code, "message": msg}}}

    def route(req):
        p, q = req["path"], req["q"]
        if p == "/auth/login":
            seen["logins"] = seen.get("logins", 0) + 1
            return 200, {}, {"token": "nd-jwt"}
        if p == "/api/song":
            assert req["headers"].get("x-nd-authorization") == "Bearer nd-jwt"
            if q.get("_sort") == "play_date":                 # 最近播放：按单曲最后播放时间倒序，没放过的排最后
                seen["native_recent"] = q
                if seen.get("recent_fail"):
                    return 500, {}, b"boom"
                played = [] if seen.get("recent_empty") else [
                    {"id": "r1", "title": "昨晚放的", "artist": "A", "album": "专辑", "coverArt": "al-r1", "duration": 200,
                     "playDate": "2026-11-29T15:00:00Z", "playCount": 3},
                    {"id": "r2", "title": "前天放的", "artist": "B", "duration": 180, "playDate": "2026-11-28T09:00:00Z"}]
                return 200, {"X-Total-Count": "120"}, played + [
                    {"id": "never1", "title": "没放过", "artist": "C"},
                    {"id": "never2", "title": "零时间", "playDate": "0001-01-01T00:00:00Z"}]
            seen["native"] = q
            start = int(q["_start"])
            return 200, {"X-Total-Count": "120"}, [{"id": "n%d" % i, "title": "N%d" % i, "artist": "A"}
                                                    for i in range(start, min(start + 100, 120))]
        if not p.startswith("/rest/"):
            return 404, {}, b"nope"
        ep = p[len("/rest/"):].replace(".view", "")
        seen.setdefault("eps", []).append(ep)
        # 认证
        if "t" in q:
            if kind == "ldap":
                return fail(41, "Token authentication not supported for LDAP users.")
            if q["t"] != hashlib.md5((PW + q["s"]).encode()).hexdigest():
                return fail(40, "Wrong username or password.")
            seen["mode"] = "token"
        elif "p" in q:
            if q["p"] != "enc:" + PW.encode().hex():
                return fail(40)
            seen["mode"] = "plain"
        else:
            return fail(10)
        if ep == "ping":
            return ok({})
        if ep == "getPlaylists":
            pl = {"id": "pl-1", "name": "我的歌单"}
            if kind != "gonic":
                pl["songCount"] = 2
            return ok({"playlists": {"playlist": [pl]}})
        if ep == "getPlaylist":
            tid = "tr-1" if kind == "gonic" else "s1"
            return ok({"playlist": {"entry": [{"id": tid, "title": "晴天", "artist": "周", "album": "叶惠美",
                                              "coverArt": "al-1", "duration": 269}]}})
        if ep == "search3":
            seen.setdefault("queries", []).append(q.get("query"))
            if kind == "gonic" and q.get("query") == "":
                return ok({"searchResult3": {}})
            return ok({"searchResult3": {"song": [{"id": "tr-%d" % i, "title": "T%d" % i, "duration": 10} for i in range(3)]}})
        if ep == "getStarred2":
            return ok({"starred2": {"song": {"id": "s9", "title": "收藏的歌"}}})
        if ep == "getLyricsBySongId":
            if kind == "gonic":
                return fail(70, "not found")
            return ok({"lyricsList": {"structuredLyrics": [{"line": [{"start": 1000, "value": "第一句"}]}]}})
        if ep == "getSong":
            return ok({"song": {"id": q["id"], "title": "晴天", "artist": "周"}})
        if ep == "getLyrics":
            return ok({"lyrics": {"artist": q.get("artist"), "title": q.get("title"), "value": "[00:02.00]故事的小黄花"}})
        if ep == "getCoverArt":
            return 200, {"Content-Type": "image/png"}, b"\x89PNG-fake"
        if ep == "stream":
            seen["stream_q"] = q
            rng = req["headers"].get("range")
            if q.get("id") == "redirect-private":
                return 302, {"Location": "http://10.0.0.7/internal"}, b""
            if rng == "bytes=10-19":
                return 206, {"Content-Type": "audio/mpeg", "Content-Range": "bytes 10-19/%d" % len(AUDIO),
                             "Accept-Ranges": "bytes"}, AUDIO[10:20]
            return 200, {"Content-Type": "audio/mpeg", "Accept-Ranges": "bytes"}, AUDIO
        return fail(0, "unknown " + ep)
    return route


class MusicBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = K.App()

    @classmethod
    def tearDownClass(cls):
        cls.app.close()

    def setUp(self):
        K.reset_state()
        self.fakes = []

    def tearDown(self):
        for f in self.fakes:
            f.close()

    def fake(self, kind):
        seen = {}
        f = K.Fake(subsonic_route(kind, seen))
        f.seen = seen
        self.fakes.append(f)
        return f

    def add(self, typ, values, name="测试源", status=200):
        st, r = self.app.js("POST", "/api/settings/music/save", {"type": typ, "name": name, "values": values})
        self.assertEqual(st, status, r)
        return r.get("id")


class SubsonicTest(MusicBase):
    def test_navidrome_sample_full_flow(self):
        f = self.fake("navidrome")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": PW})
        self.assertRegex(sid, r"^sub[0-9a-f]{6}$")
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertEqual(st, 200)
        self.assertEqual(d["direct"], False)
        self.assertEqual(d["source"]["id"], sid)
        self.assertIn("sort", d["source"]["caps"])
        self.assertIn("liked", d["source"]["caps"])
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(d["playlists"], [{"id": sid + ":pl-1", "name": "我的歌单", "songCount": 2}])
        self.assertEqual(d["special"][0]["kind"], "liked")
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":pl-1")
        self.assertEqual(d["tracks"][0], {"id": sid + ":s1", "title": "晴天", "artist": "周", "album": "叶惠美",
                                          "coverArt": sid + ":al-1", "duration": 269})
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":_liked")
        self.assertEqual(d["tracks"][0]["id"], sid + ":s9")
        # 最近播放（Navidrome 原生 API，_sort=play_date）
        self.assertEqual([x["kind"] for x in self.app.js("GET", "/api/player/playlists")[1]["special"]], ["liked", "recent"])
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":_recent")
        self.assertEqual(st, 200, d)
        self.assertEqual(d["tracks"], [{"id": sid + ":r1", "title": "昨晚放的", "artist": "A", "album": "专辑",
                                        "coverArt": sid + ":al-r1", "duration": 200},
                                       {"id": sid + ":r2", "title": "前天放的", "artist": "B", "album": "",
                                        "coverArt": "", "duration": 180}])          # 没放过的（playDate 空/零时间）截掉
        self.assertEqual((f.seen["native_recent"]["_order"], f.seen["native_recent"]["_start"], f.seen["native_recent"]["_end"]),
                         ("DESC", "0", "100"))
        f.seen["recent_empty"] = True
        self.assertEqual(self.app.js("GET", "/api/player/playlist?id=" + sid + ":_recent")[1]["tracks"], [])
        f.seen["recent_fail"] = True
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":_recent")
        self.assertEqual((st, d["msg"]), (502, "最近播放读取失败"))
        f.seen["recent_fail"] = False
        st, d = self.app.js("GET", "/api/player/songs?sort=newest&offset=100")
        self.assertEqual(len(d["tracks"]), 20)
        self.assertFalse(d["hasMore"])
        self.assertEqual(f.seen["native"]["_order"], "DESC")
        self.assertTrue(d["tracks"][0]["id"].startswith(sid + ":n"))
        st, hd, body = self.app.req("GET", "/api/player/stream?id=" + sid + ":s1", headers={"Range": "bytes=10-19"})
        self.assertEqual((st, body), (206, AUDIO[10:20]))
        self.assertEqual(hd["content-range"], "bytes 10-19/%d" % len(AUDIO))
        self.assertEqual(f.seen["stream_q"]["id"], "s1")
        self.assertEqual(f.seen["mode"], "token")
        st, hd, body = self.app.req("GET", "/api/player/cover?id=" + sid + ":al-1")
        self.assertEqual((st, hd["content-type"], body), (200, "image/png", b"\x89PNG-fake"))
        st, hd, body = self.app.req("GET", "/api/player/lyrics?id=" + sid + ":s1")
        self.assertEqual(body.decode(), "[00:01.000]第一句")
        st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
        self.assertTrue(r["ok"], r)
        self.assertIn("navidrome", r["msg"])
        for b in self.app.bodies:
            self.assertNotIn(PW.encode(), b)
            self.assertNotIn(PW.encode().hex().encode(), b)

    def test_gonic_differences(self):
        f = self.fake("gonic")
        sid = self.add("subsonic", {"url": f.url + "/", "username": "u", "password": PW})
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertNotIn("sort", d["source"]["caps"])
        self.assertNotIn("recent", d["source"]["caps"])               # 非 Navidrome：不做最近播放，不显示入口
        self.assertEqual([x["kind"] for x in self.app.js("GET", "/api/player/playlists")[1]["special"]], ["liked"])
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":_recent")
        self.assertEqual((st, d["msg"]), (404, "这个音源不支持最近播放"))
        self.assertNotIn("/api/song", [c["path"] for c in f.calls])
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(d["playlists"][0]["songCount"], 0)        # Gonic 不给 songCount
        st, d = self.app.js("GET", "/api/player/songs?sort=newest")  # 不支持排序：按默认走 search3
        self.assertEqual(st, 200)
        self.assertEqual(len(d["tracks"]), 3)
        self.assertEqual(f.seen["queries"][-2:], ["", "*"])          # 空关键词没结果，退到 "*"
        self.assertNotIn("native", f.seen)
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":pl-1")
        self.assertEqual(d["tracks"][0]["id"], sid + ":tr-1")
        st, hd, body = self.app.req("GET", "/api/player/lyrics?id=" + sid + ":tr-1")
        self.assertEqual(body.decode(), "[00:02.00]故事的小黄花")       # getLyricsBySongId 不支持 → getSong + getLyrics

    def test_ldap_falls_back_to_plain_hex(self):
        f = self.fake("ldap")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": PW})
        st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
        self.assertTrue(r["ok"], r)
        self.assertEqual(f.seen["mode"], "plain")
        self.app.js("GET", "/api/player/playlists")
        last = [c for c in f.calls if c["path"].endswith("getPlaylists.view")][-1]["q"]
        self.assertEqual(last["p"], "enc:" + PW.encode().hex())
        self.assertNotIn("t", last)                                   # 降级结果记住了，不再先试 token
        self.assertEqual(last["v"], "1.12.0")

    def test_auth_failure(self):
        f = self.fake("navidrome")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": "wrong-pass-XYZ"})
        out = []
        with patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
            st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
            st2, r2 = self.app.js("GET", "/api/player/playlists")
        self.assertFalse(r["ok"])
        self.assertEqual(r["msg"], "连不上或账号密码不对")
        self.assertEqual(st2, 502)
        st, lst = self.app.js("GET", "/api/settings/music")
        s = [x for x in lst["sources"] if x["id"] == sid][0]
        self.assertEqual(s["secrets"], {"apiKey": False, "password": True})      # 2026-12-05 起多了 apiKey（只给有没有）
        self.assertNotIn("password", s["values"])
        for b in self.app.bodies:
            self.assertNotIn(b"wrong-pass-XYZ", b)
        self.assertFalse([o for o in out if "wrong-pass" in o or "t=" in o])

    def test_validation(self):
        self.add("subsonic", {"url": "ftp://x", "username": "u", "password": "p"}, status=400)
        self.add("subsonic", {"url": "http://u:p@x.example", "username": "u", "password": "p"}, status=400)
        self.add("nope", {}, status=400)
        st, r = self.app.js("POST", "/api/settings/music/save", {"type": "subsonic", "values": {}}, xwb=False)
        self.assertEqual(st, 403)
        st, r = self.app.js("POST", "/api/settings/music/save", {"type": "subsonic", "values": {}},
                            headers={"Origin": "http://evil.example"})
        self.assertEqual(st, 403)
        st, r = self.app.js("POST", "/api/player/source", {"id": "nd"}, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(st, 403)
        st, r = self.app.js("GET", "/api/settings/music", auth=False)
        self.assertEqual(st, 401)
        st, r = self.app.js("GET", "/api/player/direct")
        self.assertEqual(st, 503)                                     # 什么都没配：和以前一样 503


class LegacyNavidromeTest(MusicBase):
    """旧 navidrome.json 接管成 id=nd 的 Subsonic 源：文件格式不变、配置不丢。"""

    def write_nd(self, direct=False):
        with open(player.NAVIDROME_FILE, "w") as fh:
            json.dump({"url": "https://nd.example.test", "username": "olduser", "password": PW, "direct": direct}, fh)
        os.chmod(player.NAVIDROME_FILE, 0o600)

    def test_takeover_without_writing(self):
        self.write_nd(direct=True)
        raw = open(player.NAVIDROME_FILE, "rb").read()
        st, d = self.app.js("GET", "/api/settings/music")
        self.assertEqual(d["active"], "nd")
        nd = d["sources"][0]
        self.assertEqual((nd["id"], nd["type"], nd["legacy"], nd["configured"], nd["active"]), ("nd", "subsonic", True, True, True))
        self.assertEqual(nd["values"], {"url": "https://nd.example.test", "username": "olduser", "direct": True})
        self.assertEqual(nd["secrets"], {"apiKey": False, "password": True})
        self.assertIn("sort", nd["caps"])
        self.assertFalse(os.path.exists(music.sources_file()))       # 只读：不写任何文件
        self.assertEqual(open(player.NAVIDROME_FILE, "rb").read(), raw)
        st, d = self.app.js("GET", "/api/player/direct")           # 直连信息和以前一样
        self.assertTrue(d["direct"])
        self.assertEqual(d["base"], "https://nd.example.test")
        self.assertEqual(d["sid"], "nd")
        self.assertNotIn(PW, json.dumps(d))
        st, d = self.app.js("GET", "/api/settings/navidrome")       # 旧接口照常
        self.assertEqual(d["navidrome"]["username"], "olduser")

    def test_add_switch_rename_keep_password(self):
        self.write_nd()
        f = self.fake("navidrome")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": PW}, name="家里 Gonic")
        st, d = self.app.js("GET", "/api/settings/music")
        self.assertEqual(d["active"], "nd")                            # 加新源不抢激活
        st, r = self.app.js("POST", "/api/player/source", {"id": sid})
        self.assertEqual((st, r["active"]), (200, sid))
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertEqual(d["source"]["name"], "家里 Gonic")
        self.assertEqual([s["id"] for s in d["sources"]], ["nd", sid])
        # 改 nd 的名字，密码留空 = 沿用
        st, r = self.app.js("POST", "/api/settings/music/save", {"id": "nd", "name": "老 Navidrome",
                            "values": {"url": "https://nd.example.test", "username": "olduser", "password": ""}})
        self.assertEqual(st, 200, r)
        cfg = json.load(open(player.NAVIDROME_FILE))
        self.assertEqual(cfg["password"], PW)
        self.assertEqual(oct(os.stat(player.NAVIDROME_FILE).st_mode & 0o777), "0o600")
        self.assertEqual(oct(os.stat(music.sources_file()).st_mode & 0o777), "0o600")
        saved = json.load(open(music.sources_file()))
        self.assertEqual(saved["names"]["nd"], "老 Navidrome")
        self.assertEqual(saved["active"], sid)
        self.assertNotIn(PW, json.dumps([s for s in saved["sources"] if s["id"] == "nd"]))   # nd 的凭据不复制
        # 删掉新源 → 回到 nd
        st, r = self.app.js("POST", "/api/settings/music/delete", {"id": sid})
        self.assertEqual(st, 200)
        self.assertEqual(self.app.js("GET", "/api/player/direct")[1]["source"]["id"], "nd")

    def test_queue_isolation_after_switch(self):
        """切源后：续播队列里的 nd 老 id 仍回 nd，新源的 id 带前缀；源删了明确报「音源已删除」。"""
        self.write_nd()
        f = self.fake("navidrome")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": PW})
        self.app.js("POST", "/api/player/source", {"id": sid})
        src, raw = music.split("song-1")
        self.assertEqual((src.sid, raw), ("nd", "song-1"))
        src, raw = music.split(sid + ":s1")
        self.assertEqual((src.sid, raw), (sid, "s1"))
        st, r = self.app.js("GET", "/api/player/stream?id=jf00aa11:abc")
        self.assertEqual((st, r["code"]), (404, "gone"))
        # 续播记录里混着两个源的歌：存得进、读得回，id 原样
        q = [{"id": "song-1", "title": "老歌"}, {"id": sid + ":s1", "title": "新歌"}]
        st, r = self.app.js("POST", "/api/player/state", {"device": {"id": "dev-abcdef12", "name": "Mac"}, "at": 1,
                            "song": q[1], "queue": q, "index": 1, "position": 3})
        self.assertEqual(st, 200, r)
        st, r = self.app.js("GET", "/api/player/state")
        self.assertEqual([t["id"] for t in r["state"]["queue"]], ["song-1", sid + ":s1"])
        st, hd, body = self.app.req("GET", "/api/player/stream?id=" + sid + ":s1")
        self.assertEqual((st, body), (200, AUDIO))
        nd_calls = [c for c in f.calls if c["q"].get("id") == "song-1"]
        self.assertEqual(nd_calls, [])                                 # nd 的 id 不会被发到新源


class CapsTest(MusicBase):
    """能力注册表：music.search / music.playlists / music.recent / music.now_playing（read，Agent 可用，不开放写）。"""

    def test_caps(self):
        from wbcore.plugins import capabilities as caps
        for n in ("music.search", "music.playlists", "music.recent", "music.now_playing"):
            c = caps.get(n)
            self.assertEqual((c["mode"], c["provider"], c["agent"]), ("read", "core", True), n)
        self.assertFalse([n for n in caps.list_names() if n.startswith("music.") and caps.get(n)["mode"] != "read"]
                         if hasattr(caps, "list_names") else [])
        code, out = caps.call("agent:a1", "music.search", {"q": "T"})
        self.assertEqual(code, 400)                                   # 没配源
        f = self.fake("navidrome")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": PW})
        code, out = caps.call("agent:a1", "music.search", {"q": "T", "limit": 2})
        self.assertEqual(code, 200, out)
        self.assertEqual([t["id"] for t in out["tracks"]], [sid + ":tr-0", sid + ":tr-1"])
        code, out = caps.call("agent:a1", "music.playlists", {})
        self.assertEqual([p["id"] for p in out["playlists"]], [sid + ":_liked", sid + ":pl-1"])
        code, out = caps.call("agent:a1", "music.playlists", {"id": sid + ":pl-1"})
        self.assertEqual(out["tracks"][0]["title"], "晴天")
        code, out = caps.call("agent:a1", "music.recent", {"limit": 1})
        self.assertEqual((code, [t["id"] for t in out["tracks"]], out["total"]), (200, [sid + ":r1"], 2))
        self.assertEqual(set(out["tracks"][0]), {"id", "title", "artist", "album", "duration"})
        code, out = caps.call("agent:a1", "music.playlists", {"id": sid + ":_recent"})
        self.assertEqual((code, out["total"]), (200, 2))
        self.assertEqual(caps.call("agent:a1", "music.recent", {"limit": 101})[0], 400)
        code, out = caps.call("agent:a1", "music.now_playing", {})
        self.assertEqual((code, out["state"]), (200, None))
        self.app.js("POST", "/api/player/state", {"device": {"id": "dev-abcdef12", "name": "iPhone"}, "at": 5,
                    "song": {"id": sid + ":s1", "title": "晴天", "duration": 269}, "position": 31, "playing": True})
        code, out = caps.call("agent:a1", "music.now_playing", {})
        self.assertEqual((out["state"]["song"]["title"], out["state"]["device"], out["state"]["playing"]), ("晴天", "iPhone", True))
        self.assertEqual(caps.call("agent:a1", "music.search", {"q": "T", "bogus": 1})[0], 400)


class SSRFTest(MusicBase):
    def test_policy(self):
        pol = net.Policy(trusted=["http://192.168.1.5:4533"], suffixes=(".music.126.net",))
        pol.check("http://192.168.1.5:4533/rest/ping.view")                   # 管理员配的主机：放行
        for bad in ("http://192.168.1.5:22/", "http://127.0.0.1/", "http://10.0.0.1/", "http://169.254.169.254/latest",
                    "http://[::1]/", "http://evil.example.com/", "file:///etc/passwd", "http://u:p@m7.music.126.net/x",
                    "gopher://m7.music.126.net/"):
            self.assertRaises(net.Blocked, pol.check, bad)
        with patch.object(net, "_resolve", return_value=["127.0.0.1"]):
            self.assertRaises(net.Blocked, pol.check, "http://m7.music.126.net/a.mp3")   # 白名单域名解析到内网也拒
        with patch.object(net, "_resolve", return_value=["59.111.1.1"]):
            pol.check("http://m7.music.126.net/a.mp3")
        self.assertRaises(net.Blocked, pol.check, "http://music.126.net.evil.com/")
        self.assertFalse(net.ip_public("::ffff:10.0.0.1"))
        self.assertTrue(net.ip_public("8.8.8.8"))

    def test_redirect_to_private_blocked(self):
        f = self.fake("navidrome")
        sid = self.add("subsonic", {"url": f.url, "username": "u", "password": PW})
        out = []
        with patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
            st, r = self.app.js("GET", "/api/player/stream?id=" + sid + ":redirect-private")
        self.assertEqual((st, r.get("code")), (502, "blocked"))
        self.assertTrue(any("拦下" in o for o in out))
        self.assertFalse([o for o in out if "t=" in o or PW in o])

    def test_cross_host_redirect_strips_auth(self):
        target = K.Fake(lambda req: (200, {"Content-Type": "audio/mpeg"}, b"cdn-audio"))
        self.fakes.append(target)
        port = target.srv.server_address[1]
        origin = K.Fake(lambda req: (302, {"Location": "http://cdn.music.126.net:%d/x.mp3" % port}, b""))
        self.fakes.append(origin)
        pol = net.Policy(trusted=[origin.url], suffixes=(".music.126.net",))
        import urllib.request
        req = urllib.request.Request(origin.url + "/a", headers={"Authorization": "Bearer SECRET", "Cookie": "MUSIC_U=SECRET",
                                                                  "X-Emby-Token": "SECRET"})
        real = net._resolve
        npx = "127.0.0.1,localhost,cdn.music.126.net"
        with patch.dict(os.environ, {"NO_PROXY": npx, "no_proxy": npx}), patch.object(net, "_resolve", side_effect=lambda h, p: ["127.0.0.1"] if h == "cdn.music.126.net" else real(h, p)), \
                patch.object(net, "ip_public", return_value=True), \
                patch("socket.getaddrinfo", side_effect=lambda h, *a, **k: __import__("socket")._socket.getaddrinfo(
                    "127.0.0.1" if h == "cdn.music.126.net" else h, *a, **k)):
            with net.open(req, 10, pol) as resp:
                self.assertEqual(resp.read(), b"cdn-audio")
        hd = target.calls[-1]["headers"]
        for k in ("authorization", "cookie", "x-emby-token"):
            self.assertNotIn(k, hd)


if __name__ == "__main__":
    unittest.main()
