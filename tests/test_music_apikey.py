"""Subsonic / Navidrome 的 API Key 认证（2026-12-05，OpenSubsonic apiKeyAuthentication，Navidrome 0.65+）。

优先级：填了用户名 + 密码就全部用账号密码（Subsonic token+salt、原生 API 照旧），Key 不用；
只有没填账号密码、只填 Key 时才用 Key：请求只带 apiKey/v/c/f（不带 u/p/t/s），44 → auth，
原生 API（排序 / 最近播放）不可用：能力集不声明、排序降级为 search3 默认顺序、最近播放 not_supported。
旧 navidrome.json（nd 源）同样支持 apiKey 键；没有 apiKey 的旧文件行为不变；info / 设置列表绝不回传 Key。全部本地假服务器。"""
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
import urllib.parse
from unittest.mock import patch

from wbcore import music, player
from wbcore.music import subsonic

PW = "pw-SECRET-456"
KEY = "nds_AbCdEfGhIjKlMnOpQrStUv"          # nds_ + 22 位 base62
BAD_KEY = "nds_ZZZZZZZZZZZZZZZZZZZZZZ"
AUTH_Q = ("u", "p", "t", "s")


def nd_route(seen):
    """Navidrome 0.65 风格：Subsonic 认 apiKey（和 u/p/t/s 同时出现报 43，Key 不对报 44）；原生 API 只认用户名密码。"""
    def ok(extra=None):
        root = {"status": "ok", "version": "1.16.1", "type": "navidrome", "serverVersion": "0.65.0", "openSubsonic": True}
        root.update(extra or {})
        return 200, {}, {"subsonic-response": root}

    def fail(code):
        return 200, {}, {"subsonic-response": {"status": "failed", "version": "1.16.1", "error": {"code": code, "message": "x"}}}

    def route(req):
        p, q = req["path"], req["q"]
        if p == "/auth/login":
            body = json.loads(req["body"].decode() or "{}")
            seen.setdefault("logins", []).append(body.get("username"))
            if body.get("password") != PW:
                return 401, {}, {"error": "bad"}
            return 200, {}, {"token": "nd-jwt"}
        if p == "/api/song":
            if req["headers"].get("x-nd-authorization") != "Bearer nd-jwt":
                return 401, {}, b""
            seen["native"] = q
            if q.get("_sort") == "play_date":
                return 200, {"X-Total-Count": "1"}, [{"id": "r1", "title": "R", "playDate": "2026-12-01T10:00:00Z"}]
            return 200, {"X-Total-Count": "2"}, [{"id": "n1", "title": "N1"}, {"id": "n2", "title": "N2"}]
        if not p.startswith("/rest/"):
            return 404, {}, b"nope"
        ep = p[len("/rest/"):].replace(".view", "")
        if "apiKey" in q:
            if any(k in q for k in AUTH_Q):
                return fail(43)
            if q["apiKey"] != KEY:
                return fail(44)
            seen.setdefault("modes", []).append("key")
        elif "t" in q:
            if q["t"] != hashlib.md5((PW + q["s"]).encode()).hexdigest():
                return fail(40)
            seen.setdefault("modes", []).append("token")
        elif "p" in q:
            seen.setdefault("modes", []).append("plain")
            return fail(40)
        else:
            return fail(10)
        if ep == "ping":
            return ok()
        if ep == "getPlaylists":
            return ok({"playlists": {"playlist": [{"id": "pl-1", "name": "歌单", "songCount": 1}]}})
        if ep == "search3":
            seen.setdefault("search", []).append(q.get("query"))
            return ok({"searchResult3": {"song": [{"id": "s%d" % i, "title": "T%d" % i} for i in range(3)]}})
        if ep == "getStarred2":
            return ok({"starred2": {"song": []}})
        return fail(0)
    return route


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = K.App()

    @classmethod
    def tearDownClass(cls):
        cls.app.close()

    def setUp(self):
        K.reset_state()
        self.fakes = []
        self.app.bodies[:] = []

    def tearDown(self):
        for f in self.fakes:
            f.close()

    def fake(self):
        seen = {}
        f = K.Fake(nd_route(seen))
        f.seen = seen
        self.fakes.append(f)
        return f

    def save(self, values, sid=None, status=200, typ="subsonic"):
        body = {"type": typ, "name": "ND", "values": values}
        if sid:
            body["id"] = sid
        st, r = self.app.js("POST", "/api/settings/music/save", body)
        self.assertEqual(st, status, r)
        return r

    def rest_calls(self, f):
        return [c["q"] for c in f.calls if c["path"].startswith("/rest/")]

    def no_key_leak(self, skip_direct=False):
        for b in self.app.bodies:
            if skip_direct and b'"direct": true' in b:
                continue
            self.assertNotIn(KEY.encode(), b)


class KeyOnlyTest(Base):
    def test_params_caps_and_fallbacks(self):
        f = self.fake()
        sid = self.save({"url": f.url, "apiKey": KEY})["id"]
        st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
        self.assertTrue(r["ok"], r)
        st, d = self.app.js("GET", "/api/player/direct")
        caps = d["source"]["caps"]
        self.assertNotIn("sort", caps)                       # 原生 API 只认账号密码：只有 Key 时不声明
        self.assertNotIn("recent", caps)
        self.assertIn("playlists", caps)
        self.assertEqual([x["kind"] for x in self.app.js("GET", "/api/player/playlists")[1]["special"]], ["liked"])
        st, d = self.app.js("GET", "/api/player/songs?sort=newest")           # 排序降级为 search3 默认顺序，不报错
        self.assertEqual(st, 200, d)
        self.assertEqual([t["id"] for t in d["tracks"]], [sid + ":s0", sid + ":s1", sid + ":s2"])
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":_recent")
        self.assertEqual(st, 404)
        src = music.get(sid)
        with self.assertRaises(music.MusicError) as cm:
            src.recent()
        self.assertEqual(cm.exception.code, "not_supported")
        self.assertNotIn("/auth/login", [c["path"] for c in f.calls])
        self.assertNotIn("/api/song", [c["path"] for c in f.calls])
        qs = self.rest_calls(f)
        self.assertTrue(qs)
        for q in qs:
            self.assertEqual(q["apiKey"], KEY)
            self.assertEqual((q["v"], q["c"], q["f"]), (subsonic.API_VERSION, subsonic.CLIENT, "json"))
            for k in AUTH_Q:
                self.assertNotIn(k, q)
        self.assertEqual(set(f.seen["modes"]), {"key"})
        st, lst = self.app.js("GET", "/api/settings/music")
        s = [x for x in lst["sources"] if x["id"] == sid][0]
        self.assertEqual(s["secrets"], {"apiKey": True, "password": False})
        self.assertNotIn("apiKey", s["values"])
        self.no_key_leak()

    def test_invalid_key_is_auth_no_fallback(self):
        f = self.fake()
        sid = self.save({"url": f.url, "apiKey": BAD_KEY})["id"]
        out = []
        with patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
            st, r = self.app.js("POST", "/api/settings/music/test", {"id": sid})
            st2, r2 = self.app.js("GET", "/api/player/playlists")
        self.assertFalse(r["ok"])
        self.assertIn("API Key", r["msg"])
        self.assertEqual(st2, 502)
        self.assertEqual(subsonic.json_call({"url": f.url, "apiKey": BAD_KEY}, "ping"), (None, "auth"))   # 44 → auth
        for q in self.rest_calls(f):                                 # 不走 41/30 降级，也不混发 u/p/t/s
            for k in AUTH_Q:
                self.assertNotIn(k, q)
        self.assertFalse([o for o in out if BAD_KEY in o or "apiKey=" in o])
        for b in self.app.bodies:
            self.assertNotIn(BAD_KEY.encode(), b)

    def test_direct_uses_key(self):
        f = self.fake()
        self.save({"url": f.url, "apiKey": KEY, "direct": True})
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertTrue(d["direct"])
        q = dict(urllib.parse.parse_qsl(d["q"]))
        self.assertEqual(set(q), {"apiKey", "v", "c"})
        self.assertEqual(q["apiKey"], KEY)


class BothTest(Base):
    def test_password_wins_when_both(self):
        """两套都填 = 全部用账号密码：Subsonic 用 token+salt、原生 API 登录、排序 / 最近播放都在，Key 不用。"""
        f = self.fake()
        sid = self.save({"url": f.url, "apiKey": KEY, "username": "u", "password": PW, "direct": True})["id"]
        st, d = self.app.js("GET", "/api/player/direct")
        self.assertIn("sort", d["source"]["caps"])
        self.assertIn("recent", d["source"]["caps"])
        q = dict(urllib.parse.parse_qsl(d["q"]))                    # 直连跟随实际用的那套：token
        self.assertEqual(set(q), {"u", "t", "s", "v", "c"})
        st, d = self.app.js("GET", "/api/player/songs?sort=newest")
        self.assertEqual([t["id"] for t in d["tracks"]], [sid + ":n1", sid + ":n2"])
        self.assertEqual(f.seen["logins"], ["u"])
        self.assertEqual(f.seen["native"]["_sort"], "created_at")
        st, d = self.app.js("GET", "/api/player/playlist?id=" + sid + ":_recent")
        self.assertEqual((st, [t["id"] for t in d["tracks"]]), (200, [sid + ":r1"]))
        for q in self.rest_calls(f):
            self.assertNotIn("apiKey", q)
            self.assertIn("t", q)
        self.assertEqual(set(f.seen["modes"]), {"token"})
        self.no_key_leak()


class ValidationTest(Base):
    def test_save_rules(self):
        r = self.save({"url": "http://m.example.test"}, status=400)
        self.assertEqual(r["msg"], "填 API Key，或者填用户名和密码")
        r = self.save({"url": "http://m.example.test", "username": "u"}, status=400)
        self.assertEqual(r["msg"], "填 API Key，或者填用户名和密码")
        r = self.save({"url": "http://m.example.test", "password": PW}, status=400)   # 没用户名的密码不算
        self.assertEqual(r["msg"], "填 API Key，或者填用户名和密码")
        r = self.save({"url": "http://m.example.test", "apiKey": "bad key!"}, status=400)
        self.assertIn("API Key 格式不对", r["msg"])
        r = self.save({"url": "http://m.example.test", "apiKey": KEY, "username": "u"}, status=400)
        self.assertIn("用户名和密码要一起填", r["msg"])
        self.save({"url": "http://m.example.test", "username": "u", "password": PW})     # 只账号密码照旧
        sid = self.save({"url": "http://m.example.test", "apiKey": KEY, "username": "u", "password": PW})["id"]
        # 编辑：秘密字段留空沿用；用户名清空 = 不再用密码
        self.save({"url": "http://m.example.test", "apiKey": "", "username": "", "password": ""}, sid=sid)
        cfg = [c for c in json.load(open(music.sources_file()))["sources"] if c["id"] == sid][0]
        self.assertEqual((cfg["apiKey"], cfg["username"], cfg["password"]), (KEY, "", ""))
        self.assertTrue(music.get(sid).configured())
        self.assertEqual(oct(os.stat(music.sources_file()).st_mode & 0o777), "0o600")
        fields = {f["key"]: f for f in subsonic.SubsonicSource.FIELDS}
        self.assertEqual((fields["apiKey"]["kind"], fields["apiKey"]["secret"]), ("password", True))
        self.assertEqual(fields["apiKey"]["label"], "API Key（没填账号密码时使用）")
        self.assertFalse(fields["username"].get("required") or fields["password"].get("required"))
        self.assertTrue(fields["url"]["required"])


class LegacyNdTest(Base):
    URL = "https://nd.example.test"

    def write_nd(self, **kw):
        cfg = {"url": self.URL, "username": "olduser", "password": PW, "direct": False}
        cfg.update(kw)
        with open(player.NAVIDROME_FILE, "w") as fh:
            json.dump(cfg, fh)
        os.chmod(player.NAVIDROME_FILE, 0o600)

    def test_old_file_unchanged(self):
        self.write_nd()
        self.assertEqual(player.navidrome_config(), {"url": self.URL, "username": "olduser", "password": PW})
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(player.navidrome_api_url("ping")).query))
        self.assertEqual(set(q), {"u", "t", "s", "v", "c", "f"})
        self.assertIn("sort", music.get("nd").caps())
        st, r = self.app.js("POST", "/api/settings/music/save", {"id": "nd", "name": "老 ND",
                            "values": {"url": self.URL, "username": "olduser", "password": ""}})
        self.assertEqual(st, 200, r)
        self.assertEqual(json.load(open(player.NAVIDROME_FILE)),
                         {"url": self.URL, "username": "olduser", "password": PW, "direct": False})   # 不多 apiKey 键
        st, d = self.app.js("GET", "/api/settings/navidrome")
        self.assertFalse(d["navidrome"]["has_api_key"])

    def test_key_only_file(self):
        self.write_nd(username="", password="", apiKey=KEY, direct=True)
        self.assertEqual(player.navidrome_config(), {"url": self.URL, "apiKey": KEY})
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(player.navidrome_api_url("getSong", {"id": "x"})).query))
        self.assertEqual(q["apiKey"], KEY)
        for k in AUTH_Q:
            self.assertNotIn(k, q)
        nd = music.get("nd")
        self.assertNotIn("sort", nd.caps())
        self.assertNotIn("recent", nd.caps())
        self.assertEqual(set(dict(urllib.parse.parse_qsl(player.navidrome_direct_info()["q"]))), {"apiKey", "v", "c"})
        seen = []

        def fake_json(ep, params=None, timeout=18):
            seen.append((ep, dict(params or {})))
            return {"searchResult3": {"song": [{"id": "a1", "title": "A"}]}}, None
        with patch("wbcore.handler.navidrome_json", side_effect=fake_json), \
                patch("wbcore.handler.navidrome_sorted_songs", side_effect=AssertionError("不该走原生 API")):
            st, d = self.app.js("GET", "/api/player/songs?sort=newest")
        self.assertEqual((st, [t["id"] for t in d["tracks"]]), (200, ["a1"]))
        self.assertEqual(seen[0][0], "search3")
        self.assertEqual(subsonic.native_sorted(player.navidrome_config(), "", 0, "newest"), (None, "not_supported"))
        st, d = self.app.js("GET", "/api/settings/music")
        self.assertEqual(d["sources"][0]["secrets"], {"apiKey": True, "password": False})
        st, d = self.app.js("GET", "/api/settings/navidrome")
        self.assertTrue(d["navidrome"]["has_api_key"])
        self.assertTrue(d["navidrome"]["ok"])
        # 随手记配乐走 player.navidrome_*：照样算配好了
        from packs.notes import music as notes_music
        self.assertTrue(notes_music.configured())
        self.no_key_leak(skip_direct=True)

    def test_both_in_file_password_wins(self):
        self.write_nd(apiKey=KEY)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(player.navidrome_api_url("ping")).query))
        self.assertNotIn("apiKey", q)
        self.assertIn("t", q)
        self.assertIn("sort", music.get("nd").caps())

    def test_save_paths(self):
        self.write_nd(direct=True)
        # 新设置页：填 Key、清空用户名 → 密码清掉，文件多 apiKey，direct 保留
        st, r = self.app.js("POST", "/api/settings/music/save", {"id": "nd", "name": "ND",
                            "values": {"url": self.URL, "username": "", "password": "", "apiKey": KEY, "direct": True}})
        self.assertEqual(st, 200, r)
        cfg = json.load(open(player.NAVIDROME_FILE))
        self.assertEqual(cfg, {"url": self.URL, "username": "", "password": "", "direct": True, "apiKey": KEY})
        self.assertEqual(oct(os.stat(player.NAVIDROME_FILE).st_mode & 0o777), "0o600")
        # Key 留空 = 沿用；旧接口也认 apiKey
        st, r = self.app.js("POST", "/api/settings/navidrome/save", {"url": self.URL, "username": "", "password": ""})
        self.assertEqual(st, 200, r)
        self.assertEqual(json.load(open(player.NAVIDROME_FILE))["apiKey"], KEY)
        self.assertNotIn(KEY, json.dumps(r))
        self.assertTrue(r["navidrome"]["has_api_key"])
        # 再填回账号密码：两套都在，账号密码优先
        st, r = self.app.js("POST", "/api/settings/navidrome/save", {"url": self.URL, "username": "olduser", "password": PW})
        self.assertEqual(st, 200, r)
        self.assertEqual(player.navidrome_config(), {"url": self.URL, "apiKey": KEY, "username": "olduser", "password": PW})
        # 都没有：清楚的报错
        os.remove(player.NAVIDROME_FILE)
        st, r = self.app.js("POST", "/api/settings/navidrome/save", {"url": self.URL, "username": "", "password": ""})
        self.assertEqual((st, r["msg"]), (400, "填 API Key，或者填用户名和密码"))
        st, r = self.app.js("POST", "/api/settings/navidrome/save", {"url": self.URL, "apiKey": "no spaces allowed"})
        self.assertEqual(st, 400)
        self.assertNotIn("no spaces allowed", r["msg"])
        self.no_key_leak()


if __name__ == "__main__":
    unittest.main()
