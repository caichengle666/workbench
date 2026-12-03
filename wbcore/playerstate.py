"""播放器续播：播放状态存服务器，换设备接着放（2026-11-28 新增）。

数据 data/player_state.json（运行态，不进 Git），整台工作台一份（单用户）：
  {"version": 1, "song": {...}, "position": 秒, "queue": [{...}], "index": n, "loop": all|one|none,
   "order": list|random, "volume": 0~1 或没有, "playing": bool, "at": 设备时钟毫秒, "updated": 服务器毫秒,
   "device": {"id": 前端随机生成, "name": 「iPhone」「Windows」…}}
曲目 {id, title, artist, album, coverArt, duration}：id 是 Navidrome 曲目 id，其余只是显示信息。
- 没有文件、文件坏了、字段形状不对：读出来一律是 None（等于没有记录），不报错。
- 写：进程内锁 + flock 文件锁 + 临时文件 fsync 后 os.replace，权限 0600。
- 同一台设备的旧上报（at 不比已存的新，例如失败重试晚到）不覆盖，回 stale；不同设备后写的赢。
- queue 可省略（页面关闭时 keepalive 上报体积受限）：省略时沿用已存队列，当前歌不在里面就只放这一首。
"""
import json
import re
import threading
import time

from wbcore import util as _util

QUEUE_MAX = 500
TEXT_MAX = 200
ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
DEV_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
LOOPS = ("all", "one", "none")
ORDERS = ("list", "random")
MAX_SEC = 7 * 24 * 3600
_lock = threading.Lock()


def state_file():
    return state_path("data", "player_state.json")


def _lock_file():
    return state_path("data", "player_state.lock")


def _FileLock():
    return _util.FileLock(_lock_file())


class Bad(ValueError):
    pass


def _num(v, lo, hi, name):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < lo or v > hi:
        raise Bad("%s 不对" % name)
    return v


def _text(v, name):
    if v is None:
        return ""
    if not isinstance(v, str):
        raise Bad("%s 必须是文字" % name)
    return v[:TEXT_MAX]


def clean_track(t, name="song"):
    if not isinstance(t, dict):
        raise Bad("%s 不对" % name)
    tid = t.get("id")
    if not isinstance(tid, str) or not ID_RE.fullmatch(tid):
        raise Bad("%s.id 不对" % name)
    cover = t.get("coverArt") or ""
    if not isinstance(cover, str) or (cover and not ID_RE.fullmatch(cover)):
        raise Bad("%s.coverArt 不对" % name)
    dur = t.get("duration") or 0
    return {"id": tid, "title": _text(t.get("title"), name + ".title"), "artist": _text(t.get("artist"), name + ".artist"),
            "album": _text(t.get("album"), name + ".album"), "coverArt": cover,
            "duration": round(_num(dur, 0, MAX_SEC, name + ".duration"), 1)}


def clean(payload, prev=None):
    """校验上报内容 -> 要存的状态（不含 updated）；不合法抛 Bad。未知字段忽略。"""
    if not isinstance(payload, dict):
        raise Bad("格式不对")
    dev = payload.get("device")
    if not isinstance(dev, dict) or not isinstance(dev.get("id"), str) or not DEV_RE.fullmatch(dev["id"]):
        raise Bad("device.id 不对")
    dname = dev.get("name") or "浏览器"
    if not isinstance(dname, str):
        raise Bad("device.name 不对")
    out = {"version": 1, "device": {"id": dev["id"], "name": dname.strip()[:24] or "浏览器"}}
    out["at"] = int(_num(payload.get("at"), 1, 2 ** 53, "at"))
    out["song"] = clean_track(payload.get("song"))
    out["position"] = round(_num(payload.get("position") or 0, 0, MAX_SEC, "position"), 1)
    loop, order = payload.get("loop", "all"), payload.get("order", "list")
    if loop not in LOOPS:
        raise Bad("loop 不对")
    if order not in ORDERS:
        raise Bad("order 不对")
    out["loop"], out["order"] = loop, order
    if payload.get("volume") is not None:
        out["volume"] = round(_num(payload["volume"], 0, 1, "volume"), 2)
    playing = payload.get("playing", False)
    if not isinstance(playing, bool):
        raise Bad("playing 不对")
    out["playing"] = playing
    q = payload.get("queue")
    if q is not None:
        if not isinstance(q, list) or not q:
            raise Bad("queue 不对")
        if len(q) > QUEUE_MAX:
            raise Bad("队列最多 %d 首" % QUEUE_MAX)
        queue = [clean_track(t, "queue[%d]" % i) for i, t in enumerate(q)]
        idx = payload.get("index", 0)
        if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < len(queue):
            raise Bad("index 不对")
        if queue[idx]["id"] != out["song"]["id"]:
            raise Bad("index 指的不是当前歌曲")
        out["queue"], out["index"] = queue, idx
    else:   # 沿用已存队列
        pq = (prev or {}).get("queue") or []
        ids = [t["id"] for t in pq]
        pi = (prev or {}).get("index", -1)
        if 0 <= pi < len(pq) and ids[pi] == out["song"]["id"]:
            out["queue"], out["index"] = pq, pi
        elif out["song"]["id"] in ids:
            out["queue"], out["index"] = pq, ids.index(out["song"]["id"])
        else:
            out["queue"], out["index"] = [out["song"]], 0
    return out


def load():
    """读记录；没有、坏了、形状不对一律 None。"""
    try:
        with open(state_file(), encoding="utf-8") as f:
            d = json.load(f)
    except FileNotFoundError:
        return None
    except Exception as e:
        print("[player_state] 记录读不了，当作没有：%r" % e, flush=True)
        return None
    try:
        st = clean(d)
        upd = d.get("updated")
        if isinstance(upd, bool) or not isinstance(upd, int) or upd <= 0:
            raise Bad("updated 不对")
        st["updated"] = upd
        return st
    except Exception as e:
        print("[player_state] 记录内容不对，当作没有：%r" % e, flush=True)
        return None


def _save(d):
    _util.atomic_write_json(state_file(), d, separators=(",", ":"), makedirs=True)


def now_ms():
    return int(time.time() * 1000)


def save(payload):
    """-> (code, out)。"""
    with _lock, _FileLock():
        prev = load()
        try:
            st = clean(payload, prev)
        except Bad as e:
            return 400, {"ok": False, "msg": str(e)}
        if prev and prev["device"]["id"] == st["device"]["id"] and st["at"] <= prev["at"]:
            return 200, {"ok": True, "stale": True, "updated": prev["updated"]}
        st["updated"] = max(now_ms(), (prev or {}).get("updated", 0) + 1)
        _save(st)
    return 200, {"ok": True, "updated": st["updated"]}


def api_get():
    return {"ok": True, "state": load(), "now": now_ms(), "queueMax": QUEUE_MAX}


from wbcore.config import state_path  # noqa: E402
