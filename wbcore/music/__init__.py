"""音乐源注册表（2026-11-29）：多个源、同一时间激活一个、歌曲 id 带源前缀。

配置 data/music/sources.json（0600，原子写 + 文件锁）：
  {"version": 1, "active": "<源 id>", "sources": [{"id", "type", "name", …各类型字段（密码 / API Key 只在这里）}],
   "names": {"nd": "我的 Navidrome"}}
网易云登录 cookie 另存 data/music/netease.json（按源 id 分开），见 netease.py。
网易云源有 mode（builtin 内置直连 / proxy 自建兼容服务）；升级前没有 mode 的按「填了地址 = proxy」理解，配置文件不用迁移。

旧 navidrome.json 的接管（零迁移风险）：
- navidrome.json 存在（或 player.navidrome_config() 有值）时，列表里固定有一个 id 为 "nd" 的 Subsonic 源，凭据仍然从
  navidrome.json 读、改也写回它（文件格式不变：url/username/password/direct，2026-12-05 起可多一个 apiKey 键）。所以老配置不用搬、不会丢，
  回滚到旧版本也照常能用；随手记配乐（packs/notes/music.py）继续用 player.navidrome_*。
- sources.json 不存在时：激活的就是 nd（和升级前完全一样）。
- 显示名、激活状态写在 sources.json，nd 的凭据不复制进去（一份数据）。

歌曲 / 歌单 / 封面 id：
- nd 源：不加前缀（续播记录、随手记里存的老 id 照常可用）。
- 其他源："<源 id>:<上游 id>"，源 id 形如 sub3f9a / jf81c2 / ne5d0e（SID_RE）。
- 按 id 找源，不按「当前激活」找：切源后续播队列里的旧歌仍回到它自己的源，不会被当成新源的 id 去请求；
  源被删了就明确报「音源已删除」。
"""
import json
import os
import re
import secrets
import threading

from wbcore.music.base import CAPS, MusicError, NotSupported, RAW_ID_RE, RECENT_LIMIT, SPECIAL, Stream  # noqa: F401

SID_RE = re.compile(r"(?:sub|jf|ne)[a-z0-9]{4,8}")
ID_PREFIX = {"subsonic": "sub", "jellyfin": "jf", "netease": "ne"}
TYPE_LABEL = {"subsonic": "Subsonic 兼容", "jellyfin": "Jellyfin / Emby", "netease": "网易云音乐"}
MAX_SOURCES = 12
_lock = threading.Lock()
ND_HOOKS = {}     # handler 导入时填：nd 源经 handler/player 里的 navidrome_*（老行为 + 测试替身）


def _dir():
    return state_path("data", "music")


def sources_file():
    return os.path.join(_dir(), "sources.json")


def _flock():
    return _util.FileLock(os.path.join(_dir(), "sources.lock"))


def _load():
    try:
        with open(sources_file(), encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError
    except FileNotFoundError:
        d = {}
    except Exception as e:
        print("[music] sources.json 读不了，当作空：%r" % (e,), flush=True)
        d = {}
    src = [s for s in (d.get("sources") or []) if isinstance(s, dict) and SID_RE.fullmatch(str(s.get("id") or ""))
           and s.get("type") in ID_PREFIX]
    names = d.get("names") if isinstance(d.get("names"), dict) else {}
    return {"version": 1, "active": str(d.get("active") or ""), "sources": src[:MAX_SOURCES], "names": names,
            "exists": bool(d)}


def _save(d):
    out = {"version": 1, "active": d.get("active") or "", "sources": d.get("sources") or [], "names": d.get("names") or {}}
    _util.atomic_write_json(sources_file(), out, makedirs=True)


def _nd_present():
    return os.path.exists(_player.NAVIDROME_FILE) or _player.navidrome_config() is not None


def _nd_hooks():
    h = {"config": lambda: _player.navidrome_config(),
         "json": lambda ep, params=None, timeout=18: _player.navidrome_json(ep, params, timeout),
         "api_url": lambda ep, params=None: _player.navidrome_api_url(ep, params),
         "sorted": lambda q, o, s: _player.navidrome_sorted_songs(q, o, s),
         "direct": lambda: _player.navidrome_direct_info().get("direct"), "navidrome": True}
    h.update(ND_HOOKS)
    return h


def _types():
    from wbcore.music.subsonic import SubsonicSource
    out = {"subsonic": SubsonicSource}
    try:
        from wbcore.music.jellyfin import JellyfinSource
        out["jellyfin"] = JellyfinSource
    except ImportError:
        pass
    try:
        from wbcore.music.netease import NeteaseSource
        out["netease"] = NeteaseSource
    except ImportError:
        pass
    return out


def _build(cfg, d=None):
    t = _types().get(cfg.get("type"))
    if not t:
        return None
    src = t(cfg["id"], cfg)
    src.name = str(cfg.get("name") or TYPE_LABEL.get(cfg["type"]) or cfg["id"])[:40]
    return src


def _nd(d):
    from wbcore.music.subsonic import SubsonicSource
    src = SubsonicSource("nd", {"type": "subsonic"}, hooks=_nd_hooks())
    src.name = str((d.get("names") or {}).get("nd") or "Navidrome")[:40]
    return src


def all_sources(d=None):
    d = d or _load()
    out = [_nd(d)] if _nd_present() else []
    for cfg in d["sources"]:
        s = _build(cfg, d)
        if s:
            out.append(s)
    return out


def get(sid, d=None):
    for s in all_sources(d):
        if s.sid == sid:
            return s
    return None


def active(d=None):
    """当前激活的源（必须已配置完整）；记录的那个不在/没配好就用第一个配好的；都没有 None。"""
    d = d or _load()
    srcs = all_sources(d)
    for s in srcs:
        if s.sid == d["active"] and s.configured():
            return s
    for s in srcs:
        if s.configured():
            return s
    return None


def prefix(sid, raw):
    return raw if sid == "nd" else "%s:%s" % (sid, raw)


def split(value, d=None):
    """id -> (源, 上游 id)。不合法抛 MusicError(bad_id)；源被删抛 MusicError(gone)。"""
    value = str(value or "")
    if not value or len(value) > 256 or not RAW_ID_RE.fullmatch(value):
        raise MusicError("bad_id", "编号无效", 400)
    pre, sep, raw = value.partition(":")
    if sep and SID_RE.fullmatch(pre):
        src = get(pre, d)
        if not src:
            raise MusicError("gone", "这首歌所在的音源已删除", 404)
        if not raw:
            raise MusicError("bad_id", "编号无效", 400)
        return src, raw
    src = get("nd", d)
    if not src:
        raise MusicError("not_configured", "播放器音源未配置", 503)
    return src, value


def tag_tracks(src, tracks):
    out = []
    for t in tracks or []:
        if not t:
            continue
        t = dict(t)
        t["id"] = prefix(src.sid, t["id"])
        if t.get("coverArt"):
            t["coverArt"] = prefix(src.sid, t["coverArt"])
        out.append(t)
    return out


def special_lists(src, caps=None):
    """曲库里的特殊列表（我喜欢 / 每日推荐 / 最近播放），按源的能力集给：[{id（带前缀）, name, kind}]。"""
    caps = src.caps() if caps is None else caps
    return [{"id": prefix(src.sid, rid), "name": name, "kind": cap} for cap, rid, name, _ in SPECIAL if cap in caps]


def special_tracks(src, raw):
    """raw 是特殊列表的保留 id 就返回它的曲目（不带前缀），否则 None（当普通歌单处理）。
    能力集没声明的特殊列表抛 NotSupported（不去调没实现的方法）。"""
    for cap, rid, name, meth in SPECIAL:
        if raw == rid:
            if cap not in src.caps():
                raise NotSupported(name)
            return getattr(src, meth)()
    return None


def source_brief(s, active_id=""):
    return {"id": s.sid, "type": s.type, "name": s.name, "active": s.sid == active_id}


def player_info():
    """给播放器（GET /api/player/direct 的附加字段）：当前源、能力集、可切换的源。"""
    d = _load()
    act = active(d)
    out = {"sources": [source_brief(s, act.sid if act else "") for s in all_sources(d) if s.configured()]}
    if act:
        try:
            caps = sorted(act.caps())
        except MusicError:
            caps = []
        out["source"] = dict(source_brief(act, act.sid), caps=caps)
    return out


# ---- 设置页 ----
def _public_cfg(s):
    """设置页能看到的字段：秘密字段只给「有没有」。"""
    if s.sid == "nd":
        info = _player.navidrome_settings_info()
        vals = {"url": info["url"], "username": info["username"], "direct": info["direct"]}
        secrets_ = {"apiKey": info["has_api_key"], "password": info["has_password"]}     # 只给「有没有」，绝不给 Key 明文
    else:
        vals, secrets_ = {}, {}
        for f in s.FIELDS:
            if f.get("secret"):
                secrets_[f["key"]] = bool(s.cfg.get(f["key"]))
            else:
                vals[f["key"]] = s.cfg.get(f["key"], False if f.get("kind") == "bool" else "")
    return vals, secrets_


def settings_list():
    d = _load()
    act = active(d)
    out = []
    for s in all_sources(d):
        vals, sec = _public_cfg(s)
        try:
            st = s.status() if s.configured() else {}
        except Exception:
            st = {}
        try:
            caps = sorted(s.caps()) if s.configured() else []
        except Exception:
            caps = []
        out.append({"id": s.sid, "type": s.type, "type_label": TYPE_LABEL.get(s.type, s.type), "name": s.name,
                    "legacy": s.sid == "nd", "configured": s.configured(), "active": bool(act and act.sid == s.sid),
                    "values": vals, "secrets": sec, "status": st, "caps": caps})
    types = []
    for t, cls in _types().items():
        types.append({"type": t, "label": TYPE_LABEL.get(t, t), "desc": cls.label, "fields": [dict(f) for f in cls.FIELDS]})
    return {"ok": True, "sources": out, "types": types, "active": act.sid if act else ""}


def _clean_name(v, default):
    v = re.sub(r"[\x00-\x1f\x7f]", "", str(v or "")).strip()
    return (v or default)[:40]


def save_source(payload):
    """新增或修改。payload: {id?, type, name, values: {...}}。秘密字段留空 = 沿用原值。-> (code, out)"""
    if not isinstance(payload, dict):
        return 400, {"ok": False, "msg": "格式不对"}
    sid = str(payload.get("id") or "")
    vals = payload.get("values") if isinstance(payload.get("values"), dict) else {}
    with _lock, _flock():
        d = _load()
        if sid == "nd":
            try:
                # 密码 / API Key 留空 = 沿用原值（和新源的秘密字段同一约定）
                _player.navidrome_settings_save(vals.get("url"), vals.get("username"), vals.get("password"), vals.get("apiKey"))
                if _player.navidrome_settings_info()["url"]:
                    _player.navidrome_set_direct(bool(vals.get("direct")))
            except ValueError as e:
                return 400, {"ok": False, "msg": str(e)[:120]}
            d["names"]["nd"] = _clean_name(payload.get("name"), "Navidrome")
            _save(d)
            return 200, {"ok": True, "id": "nd"}
        types = _types()
        old = None
        if sid:
            old = next((c for c in d["sources"] if c["id"] == sid), None)
            if not old:
                return 404, {"ok": False, "msg": "没有这个音源"}
            typ = old["type"]
        else:
            typ = str(payload.get("type") or "")
            if typ not in types:
                return 400, {"ok": False, "msg": "不支持的音源类型"}
            if len(d["sources"]) >= MAX_SOURCES:
                return 400, {"ok": False, "msg": "最多 %d 个音源" % MAX_SOURCES}
        cls = types[typ]
        if hasattr(cls, "normalize_values"):        # 类型自己补默认值（如网易云的接入方式）
            vals = cls.normalize_values(dict(vals))
        cfg = {"id": sid or (ID_PREFIX[typ] + secrets.token_hex(3)), "type": typ,
               "name": _clean_name(payload.get("name"), TYPE_LABEL[typ])}
        try:
            for f in cls.FIELDS:
                k = f["key"]
                v = vals.get(k)
                if f.get("kind") == "bool":
                    cfg[k] = bool(v)
                    continue
                v = "" if v is None else str(v)
                if any(c in v for c in "\r\n\x00") or len(v) > 400:
                    raise ValueError("「%s」格式不对" % f["label"])
                v = v if f.get("secret") else v.strip()
                if f.get("secret") and not v and old:
                    v = old.get(k, "")
                if f.get("kind") == "select" and v not in [o[0] for o in f.get("options", [])]:
                    raise ValueError("「%s」选项不对" % f["label"])
                if f.get("kind") == "url" and v:
                    v = cls.check_url(v) if hasattr(cls, "check_url") else v
                cfg[k] = v
            cls.validate(cfg) if hasattr(cls, "validate") else None
        except ValueError as e:
            return 400, {"ok": False, "msg": str(e)[:120]}
        if old:
            d["sources"] = [cfg if c["id"] == sid else c for c in d["sources"]]
            _forget_cfg(old)
        else:
            had_active = active(d) is not None
            d["sources"].append(cfg)
            if not had_active:
                d["active"] = cfg["id"]
        _save(d)
    return 200, {"ok": True, "id": cfg["id"]}


def _forget_cfg(cfg):
    if cfg.get("type") == "subsonic":
        from wbcore.music import subsonic
        subsonic.forget()
    t = _types().get(cfg.get("type"))
    if t and hasattr(t, "forget"):
        t.forget(cfg.get("id"))


def delete_source(sid):
    with _lock, _flock():
        d = _load()
        if sid == "nd":
            _player.navidrome_settings_save("", "", "")
            d["names"].pop("nd", None)
        else:
            old = next((c for c in d["sources"] if c["id"] == sid), None)
            if not old:
                return 404, {"ok": False, "msg": "没有这个音源"}
            d["sources"] = [c for c in d["sources"] if c["id"] != sid]
            _forget_cfg(old)
            t = _types().get(old["type"])
            if t and hasattr(t, "drop"):
                t.drop(sid)
        if d["active"] == sid:
            d["active"] = ""
        _save(d)
    return 200, {"ok": True}


def activate(sid):
    with _lock, _flock():
        d = _load()
        s = get(sid, d)
        if not s:
            return 404, {"ok": False, "msg": "没有这个音源"}
        if not s.configured():
            return 400, {"ok": False, "msg": "这个音源还没配置完整"}
        d["active"] = sid
        _save(d)
    return 200, {"ok": True, "active": sid}


def test_source(sid):
    s = get(sid)
    if not s:
        return {"ok": False, "msg": "没有这个音源"}
    try:
        return {"ok": True, "msg": s.ping()}
    except MusicError as e:
        return {"ok": False, "msg": e.msg}
    except Exception as e:
        print("[music] 测试连接出错（%s）：%s" % (sid, type(e).__name__), flush=True)
        return {"ok": False, "msg": "连不上"}


from wbcore import player as _player  # noqa: E402
from wbcore import util as _util  # noqa: E402
from wbcore.config import state_path  # noqa: E402
