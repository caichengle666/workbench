"""音乐源：Jellyfin / Emby provider（API Key、用户名密码换 token、401 重登、音乐库/歌单/搜索/收藏/歌词/封面、
universal 播放 + 转码参数 + Range、令牌不进前端、最近播放）。本地假服务器。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
from tests import music_testkit as K  # noqa: I001

import json
import unittest

API_KEY = "jf-API-KEY-SECRET"
PW = "jf-pass-SECRET"
UID = "u" * 32
AUDIO = b"jellyfin-audio-bytes" * 10


def jf_route(seen):
    def authed(req):
        h = req["headers"]
        tok = h.get("x-emby-token") or ""
        auth = h.get("authorization") or ""
        good = {API_KEY} | set(seen.get("issued", []))
        return tok in good and ('Token="%s"' % tok) in auth

    def route(req):
        p, q = req["path"], req["q"]
        seen.setdefault("paths", []).append(p)
        if p == "/Users/AuthenticateByName":
            body = json.loads(req["body"] or b"{}")
            if body.get("Username") == "alice" and body.get("Pw") == PW:
                seen["n"] = seen.get("n", 0) + 1
                tok = "tok%d" % seen["n"]
                seen.setdefault("issued", []).append(tok)
                return 200, {}, {"AccessToken": tok, "User": {"Id": UID, "Name": "alice"}}
            return 401, {}, b"bad"
        if not authed(req):
            return 401, {}, b"unauthorized"
        if seen.get("expire_once") and req["headers"].get("x-emby-token") == "tok1":
            seen["expire_once"] = False
            seen["issued"].remove("tok1")
            return 401, {}, b"expired"
        if p == "/Users":
            return 200, {}, [{"Id": "other" * 6 + "xx", "Name": "bob"}, {"Id": UID, "Name": "alice"}]
        if p == "/System/Info":
            return 200, {}, {"ProductName": "Jellyfin Server", "Version": "10.9.11", "ServerName": "home"}
        if p == "/Users/%s/Items" % UID:
            seen.setdefault("items_q", []).append(q)
            if q.get("IncludeItemTypes") == "Playlist":
                return 200, {}, {"Items": [{"Id": "p" * 32, "Name": "通勤", "ChildCount": 2, "MediaType": "Audio"},
                                           {"Id": "v" * 32, "Name": "电影单", "MediaType": "Video"}], "TotalRecordCount": 2}
            if q.get("ParentId") == "p" * 32:
                return 200, {}, {"Items": [{"Id": "a" * 32, "Type": "Audio", "Name": "稻香", "Artists": ["周杰伦"],
                                            "Album": "魔杰座", "AlbumId": "b" * 32, "AlbumPrimaryImageTag": "x",
                                            "RunTimeTicks": 2230000000},
                                           {"Id": "c" * 32, "Type": "Video", "Name": "MV"}]}
            if q.get("Filters") == "IsPlayed":
                if seen.get("no_recent"):
                    return 200, {}, {"Items": [], "TotalRecordCount": 0}
                return 200, {}, {"Items": [{"Id": "e" * 32, "Type": "Audio", "Name": "刚放过", "Artists": ["周杰伦"],
                                            "RunTimeTicks": 1800000000, "UserData": {"LastPlayedDate": "2026-11-30T03:00:00Z"}},
                                           {"Id": "f" * 32, "Type": "Audio", "Name": "前天放过"}], "TotalRecordCount": 2}
            if q.get("Filters") == "IsFavorite":
                return 200, {}, {"Items": [{"Id": "d" * 32, "Type": "Audio", "Name": "收藏", "ImageTags": {"Primary": "t"}}]}
            start = int(q.get("StartIndex") or 0)
            n = 150
            items = [{"Id": "%032x" % i, "Type": "Audio", "Name": "S%d" % i} for i in range(start, min(start + 100, n))]
            return 200, {}, {"Items": items, "TotalRecordCount": n}
        if p.startswith("/Audio/") and p.endswith("/Lyrics"):
            return 200, {}, {"Lyrics": [{"Text": "还记得你说家是唯一的城堡", "Start": 125000000}]}
        if p.startswith("/Audio/") and p.endswith("/universal"):
            seen["universal"] = q
            rng = req["headers"].get("range")
            if rng == "bytes=0-9":
                return 206, {"Content-Type": "audio/mpeg", "Content-Range": "bytes 0-9/%d" % len(AUDIO)}, AUDIO[:10]
            return 200, {"Content-Type": "audio/mpeg"}, AUDIO
        if p.startswith("/Items/") and p.endswith("/Images/Primary"):
            return 200, {"Content-Type": "image/jpeg"}, b"jpeg"
        return 404, {}, b"?"
    return route


class JellyfinTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = K.App()

    @classmethod
    def tearDownClass(cls):
        cls.app.close()

    def setUp(self):
        K.reset_state()
        self.seen = {}
        self.fake = K.Fake(jf_route(self.seen))

    def tearDown(self):
        self.fake.close()

    def add(self, values, status=200):
        st, r = self.app.js("POST", "/api/settings/music/save", {"type": "jellyfin", "name": "家里 Jellyfin", "values": values})
        self.assertEqual(st, status, r)
        return r.get("id")

    def test_api_key_flow(self):
        sid = self.add({"url": self.fake.url, "api_key": API_KEY, "username": "alice", "transcode": "mp3_192"})
        st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
        self.assertTrue(r["ok"], r)
        self.assertIn("Jellyfin 10.9.11", r["msg"])
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertEqual(d["source"]["type"], "jellyfin")
        self.assertNotIn("direct", d["source"]["caps"])
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(d["playlists"], [{"id": sid + ":" + "p" * 32, "name": "通勤", "songCount": 2}])   # 视频歌单不列
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:%s" % (sid, "p" * 32))
        self.assertEqual(d["tracks"], [{"id": sid + ":" + "a" * 32, "title": "稻香", "artist": "周杰伦", "album": "魔杰座",
                                        "coverArt": sid + ":" + "b" * 32, "duration": 223}])
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_liked" % sid)
        self.assertEqual(d["tracks"][0]["coverArt"], sid + ":" + "d" * 32)
        st, d = self.app.js("GET", "/api/player/songs?sort=newest&offset=100&query=S1")
        self.assertEqual((len(d["tracks"]), d["hasMore"]), (50, False))
        q = self.seen["items_q"][-1]
        self.assertEqual((q["SortBy"], q["SortOrder"], q["SearchTerm"], q["StartIndex"]),
                         ("DateCreated,SortName", "Descending", "S1", "100"))
        st, hd, body = self.app.req("GET", "/api/player/stream?id=%s:%s" % (sid, "a" * 32), headers={"Range": "bytes=0-9"})
        self.assertEqual((st, body), (206, AUDIO[:10]))
        u = self.seen["universal"]
        self.assertEqual((u["AudioCodec"], u["MaxStreamingBitrate"], u["UserId"]), ("mp3", "192000", UID))
        self.assertNotIn("api_key", u)                                # 令牌在请求头里，不在 URL
        st, hd, body = self.app.req("GET", "/api/player/cover?id=%s:%s" % (sid, "b" * 32))
        self.assertEqual((st, body), (200, b"jpeg"))
        st, hd, body = self.app.req("GET", "/api/player/lyrics?id=%s:%s" % (sid, "a" * 32))
        self.assertEqual(body.decode(), "[00:12.500]还记得你说家是唯一的城堡")
        for b in self.app.bodies:
            self.assertNotIn(API_KEY.encode(), b)

    def test_recent(self):
        sid = self.add({"url": self.fake.url, "api_key": API_KEY, "username": "alice"})
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertIn("recent", d["source"]["caps"])
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual([(x["kind"], x["name"]) for x in d["special"]], [("liked", "我喜欢"), ("recent", "最近播放")])
        self.assertEqual(d["special"][1]["id"], sid + ":_recent")
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual(st, 200, d)
        self.assertEqual([(t["id"], t["title"]) for t in d["tracks"]], [(sid + ":" + "e" * 32, "刚放过"), (sid + ":" + "f" * 32, "前天放过")])
        self.assertEqual((d["tracks"][0]["artist"], d["tracks"][0]["duration"]), ("周杰伦", 180))
        q = [x for x in self.seen["items_q"] if x.get("Filters") == "IsPlayed"][-1]
        self.assertEqual((q["IncludeItemTypes"], q["SortBy"], q["SortOrder"], q["Limit"], q["Recursive"]),
                         ("Audio", "DatePlayed", "Descending", "100", "true"))
        self.seen["no_recent"] = True
        st, d = self.app.js("GET", "/api/player/playlist?id=%s:_recent" % sid)
        self.assertEqual((st, d["tracks"]), (200, []))
        for b in self.app.bodies:
            self.assertNotIn(API_KEY.encode(), b)

    def test_password_login_and_relogin(self):
        sid = self.add({"url": self.fake.url, "username": "alice", "password": PW})
        st, d = self.app.js("GET", "/api/player/songs")
        self.assertEqual((st, len(d["tracks"]), d["hasMore"]), (200, 100, True))
        self.assertEqual(self.seen["issued"], ["tok1"])
        self.seen["expire_once"] = True                               # 服务端让 tok1 失效 → 401 → 重登一次
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(st, 200, d)
        self.assertEqual(self.seen["issued"], ["tok2"])
        for b in self.app.bodies:
            self.assertNotIn(PW.encode(), b)
            self.assertNotIn(b"tok2", b)

    def test_bad_credentials_and_validation(self):
        self.add({"url": self.fake.url}, status=400)                  # 两样都没填
        sid = self.add({"url": self.fake.url, "username": "alice", "password": "nope"})
        st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
        self.assertFalse(r["ok"])
        self.assertIn("不对", r["msg"])
        st, d = self.app.js("GET", "/api/player/playlists")
        self.assertEqual(st, 502)


if __name__ == "__main__":
    unittest.main()
