import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 运行数据一律写临时目录，必须在 import app / wbcore 之前设好，测试不往仓库根目录写 auth.json、chat/ 等（L6）
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)
import email.message
import http.client
import json
import threading
import urllib.parse
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app


def app_set(name, value):
    """拆分后同一个名字会被多个 wbcore 模块引用，测试打补丁要每处都换掉（等同拆分前改 app 里的全局变量）。"""
    setattr(app, name, value)
    for mod in app.wbcore.MODULES:
        if hasattr(mod, name):
            setattr(mod, name, value)

TRACK_BYTES = b"0123456789"
seen = {}


def response(status, body, headers=None):
    h = email.message.Message()
    for key, value in (headers or {}).items():
        h[key] = value
    return FakeResponse(status, body, h)


class FakeResponse:
    def __init__(self, status, body, headers):
        self.status = status
        self.body = body
        self.headers = headers
        self.offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, count=-1):
        if count < 0:
            count = len(self.body) - self.offset
        data = self.body[self.offset:self.offset + count]
        self.offset += len(data)
        return data


def fake_urlopen(req, timeout=0):
    parsed = urllib.parse.urlparse(req.full_url)
    seen["url"] = req.full_url
    seen["range"] = req.get_header("Range")
    if parsed.path == "/auth/login":
        seen["logins"] = seen.get("logins", 0) + 1
        return response(200, json.dumps({"token": "fake-jwt"}).encode(), {"Content-Type": "application/json"})
    if parsed.path == "/api/song":
        params = urllib.parse.parse_qs(parsed.query)
        seen["native"] = params
        assert req.get_header("X-nd-authorization") == "Bearer fake-jwt"
        start = int(params["_start"][0])
        songs = [{"id": "native-%d" % i, "title": "Result %d" % i, "artist": "A"}
                 for i in range(start, min(start + 100, 130))]
        return response(200, json.dumps(songs).encode(), {"X-Total-Count": "130"})
    if parsed.path.endswith("/getPlaylists.view"):
        data = {"subsonic-response": {"status": "ok", "playlists": {"playlist": [
            {"id": "pl-demo", "name": "Test list", "songCount": 1}
        ]}}}
        return response(200, json.dumps(data).encode(), {"Content-Type": "application/json"})
    if parsed.path.endswith("/getPlaylist.view"):
        data = {"subsonic-response": {"status": "ok", "playlist": {"entry": [
            {"id": "song-1", "title": "Test song", "artist": "Test artist", "album": "Test album",
             "coverArt": "cover-1", "duration": 180}
        ]}}}
        return response(200, json.dumps(data).encode(), {"Content-Type": "application/json"})
    if parsed.path.endswith("/search3.view"):
        params = urllib.parse.parse_qs(parsed.query)
        seen["search"] = params
        songs = [{"id": "song-%d" % i, "title": "Result %d" % i, "artist": "A",
                  "album": "B", "coverArt": "cover-1", "duration": 12} for i in range(100)]
        data = {"subsonic-response": {"status": "ok", "searchResult3": {"song": songs}}}
        return response(200, json.dumps(data).encode(), {"Content-Type": "application/json"})
    if parsed.path.endswith("/getLyricsBySongId.view"):
        params = urllib.parse.parse_qs(parsed.query)
        if params.get("id") == ["song-empty"]:
            data = {"subsonic-response": {"status": "ok", "lyricsList": {}}}
        else:
            data = {"subsonic-response": {"status": "ok", "lyricsList": {
                "structuredLyrics": [{"line": [{"start": 1250, "value": "First"},
                                               {"start": 61500, "text": "Second"}]}]}}}
        return response(200, json.dumps(data).encode(), {"Content-Type": "application/json"})
    if parsed.path.endswith("/getCoverArt.view"):
        return response(200, b"fake-image", {"Content-Type": "image/jpeg"})
    if parsed.path.endswith("/stream.view"):
        r = req.get_header("Range")
        if r == "bytes=2-5":
            return response(206, TRACK_BYTES[2:6], {
                "Content-Type": "audio/flac", "Content-Length": "4",
                "Content-Range": "bytes 2-5/10", "Accept-Ranges": "bytes",
            })
        return response(200, TRACK_BYTES, {
            "Content-Type": "audio/flac", "Content-Length": str(len(TRACK_BYTES)),
            "Accept-Ranges": "bytes",
        })
    raise AssertionError("unexpected upstream endpoint")


app_set("navidrome_config", lambda: {"url": "https://navidrome.example", "username": "demo", "password": "not-real"})
app.AUTH["is_default"] = False
token = "test-session-token"
app._SESSIONS[token] = 9999999999
server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


def request(path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    conn.request("GET", path, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    out = (res.status, {k.lower(): v for k, v in res.getheaders()}, data)
    conn.close()
    return out


try:
    with patch.object(app.urllib.request, "urlopen", fake_urlopen):
        status, _, _ = request("/api/player/playlists")
        assert status == 401, "unauthenticated API access must be blocked"
        auth = {"Cookie": "wb_sess=" + token}
        status, _, body = request("/api/player/playlists", auth)
        assert status == 200 and json.loads(body)["playlists"][0]["id"] == "pl-demo"
        status, _, body = request("/api/player/playlist?id=pl-demo", auth)
        assert status == 200 and json.loads(body)["tracks"][0]["title"] == "Test song"
        status, headers, body = request("/api/player/cover?id=cover-1", auth)
        assert status == 200 and headers.get("content-type") == "image/jpeg" and body == b"fake-image"
        status, headers, body = request("/api/player/stream?id=song-1", dict(auth, Range="bytes=2-5"))
        assert status == 206 and body == b"2345"
        assert headers.get("content-range") == "bytes 2-5/10" and seen.get("range") == "bytes=2-5"
        status, _, body = request("/api/player/songs?query=%E6%B5%8B%E8%AF%95&offset=200", auth)
        songs = json.loads(body)
        assert status == 200 and len(songs["tracks"]) == 100 and songs["offset"] == 200
        assert songs["nextOffset"] == 300 and songs["hasMore"] is True
        assert seen["search"]["query"] == ["测试"] and seen["search"]["songCount"] == ["100"]
        assert seen["search"]["songOffset"] == ["200"] and seen["search"]["artistCount"] == ["0"]
        status, _, body = request("/api/player/songs?sort=newest&query=%E6%B5%8B%E8%AF%95", auth)
        songs = json.loads(body)
        assert status == 200 and len(songs["tracks"]) == 100 and songs["hasMore"] is True
        assert seen["native"]["_sort"] == ["created_at"] and seen["native"]["_order"] == ["DESC"]
        assert seen["native"]["title"] == ["测试"] and seen["native"]["_start"] == ["0"]
        status, _, body = request("/api/player/songs?sort=oldest&offset=100", auth)
        songs = json.loads(body)
        assert status == 200 and len(songs["tracks"]) == 30 and songs["hasMore"] is False
        assert seen["native"]["_order"] == ["ASC"] and seen["native"]["_start"] == ["100"]
        assert seen["logins"] == 1, "native authentication token should be reused"
        status, _, _ = request("/api/player/songs?sort=invalid", auth)
        assert status == 400
        status, _, _ = request("/api/player/songs?sort=newest")
        assert status == 401
        status, headers, body = request("/api/player/lyrics?id=song-1", auth)
        assert status == 200 and headers["content-type"] == "text/plain; charset=utf-8"
        assert body.decode().startswith("[00:01.250]First\n[01:01.500]Second")
        status, _, _ = request("/api/player/lyrics?id=bad%2Fid", auth)
        assert status == 400
        status, _, _ = request("/api/player/songs?offset=-1", auth)
        assert status == 400
        status, headers, body = request("/api/player/lyrics?id=song-empty", auth)
        assert status == 200 and headers["content-type"] == "text/plain; charset=utf-8"
        assert body == "[00:00.00]暂无歌词".encode("utf-8")
        status, _, _ = request("/api/player/lyrics?id=song-1")
        assert status == 401, "lyrics must retain login protection"
        query = urllib.parse.parse_qs(urllib.parse.urlparse(seen["url"]).query)
        assert "t" in query and "s" in query and "password" not in query
    print("PASS: auth gate, playlist/search pagination, lyrics LRC, cover proxy, authenticated Range streaming")
finally:
    server.shutdown()
    server.server_close()
