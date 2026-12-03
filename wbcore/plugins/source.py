"""配置型插件的通用数据源（不写代码，只写 manifest）。

manifest.json：
  "source": {
    "type": "json" | "rss" | "csv",
    "url": "https://example.com/api?key={token}",   # {设置项名} 用插件设置里的值替换（密钥放设置，不写死在 manifest）
    "path": "data.items",                           # json：取哪一层（点号分隔，数字是下标），不写就是整个返回
    "fields": {"名称": "name", "价格": "price.now"}, # 可选：每条只留这些字段并改成中文列名
    "max": 50,                                      # 最多几条（1–500，默认 50）
    "every": 600                                    # 缓存几秒（30–86400，默认 600）
  }
启用后自动有一个只读能力 <id>.source（插件页 POST /api/plugins/<id>/source、首页卡片、Agent、别的插件都能用）。
取数失败时返回上一次成功的数据，标 stale 和出错原因。
"""
import csv
import io
import json
import re
import threading
import time
import xml.etree.ElementTree as ET

from wbcore.plugins import host as _ph

TYPES = ("json", "rss", "csv")
PH_RE = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_locks = {}
_locks_lk = threading.Lock()
FAIL_BACKOFF = 60   # 取数失败后至少隔 60 秒再试，首页轮询不会把对方打爆


def _lock_for(pid):
    with _locks_lk:
        return _locks.setdefault(pid, threading.Lock())


def validate(src):
    if src is None:
        return []
    if not isinstance(src, dict):
        return ["source 要是对象"]
    errs = []
    if src.get("type") not in TYPES:
        errs.append("source.type 只能是 json / rss / csv")
    url = src.get("url")
    if not isinstance(url, str) or not re.match(r"https?://", url) or len(url) > 1000:
        errs.append("source.url 要是 http(s) 网址")
    if "path" in src and not isinstance(src["path"], str):
        errs.append("source.path 要是文字，如 \"data.items\"")
    f = src.get("fields")
    if f is not None and (not isinstance(f, dict) or len(f) > 20 or not all(isinstance(k, str) and isinstance(v, str) for k, v in f.items())):
        errs.append("source.fields 要是 {\"显示名\": \"字段\"}（最多 20 个）")
    for k, lo, hi in (("max", 1, 500), ("every", 30, 86400)):
        v = src.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi):
            errs.append("source.%s 要是 %d–%d 的整数" % (k, lo, hi))
    return errs


def _dig(obj, path):
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(obj, list) and part.lstrip("-").isdigit():
            i = int(part)
            obj = obj[i] if -len(obj) <= i < len(obj) else None
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


def _strip(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_rss(text):
    head = text[:4096] if isinstance(text, str) else ""
    if "<!DOCTYPE" in head.upper() or "<!ENTITY" in head.upper():   # 不解析 DTD / 实体，防实体膨胀
        raise ValueError("RSS 里带 DOCTYPE/ENTITY，不解析")
    root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    rows = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        row = {}
        for ch in el:
            n = _local(ch.tag)
            if n == "title":
                row["标题"] = (ch.text or "").strip()
            elif n == "link":
                row.setdefault("链接", (ch.get("href") or ch.text or "").strip())
            elif n in ("pubDate", "updated", "published", "date"):
                row.setdefault("时间", (ch.text or "").strip())
            elif n in ("description", "summary", "content"):
                row.setdefault("摘要", _strip(ch.text)[:200])
        if row:
            rows.append(row)
    return rows


def parse(src, text):
    t = src.get("type")
    if t == "rss":
        data = parse_rss(text)
    elif t == "csv":
        data = [dict(r) for r in csv.DictReader(io.StringIO(text.lstrip("\ufeff")))]
    else:
        data = _dig(json.loads(text), src.get("path"))
    if isinstance(data, list):
        data = data[:int(src.get("max") or 50)]
        f = src.get("fields")
        if f:
            data = [{k: _dig(r, v) for k, v in f.items()} if isinstance(r, dict) else r for r in data]
    return data


class SettingMissing(ValueError):
    """插件设置没填：是配置问题，不算数据源失败（不进退避，填好立刻能用）。"""


def _url(pid, url):
    vals = _ph._settings_load(pid)
    missing = []

    def sub(m):
        v = vals.get(m.group(1))
        if v in (None, ""):
            missing.append(m.group(1))
            return ""
        return urllib_quote(str(v))
    out = PH_RE.sub(sub, url)
    if missing:
        raise SettingMissing("先在插件设置里填：" + "、".join(missing))
    return out


def fetch(pid, src, force=False):
    """同一插件同时只取一次（其余等它，拿缓存）；force 也受失败退避限制。"""
    with _lock_for(pid):
        return _fetch(pid, src, force)


def _fetch(pid, src, force):
    cache_file = _ph._pdata(pid, "source.json")
    cache = _ph._read_json(cache_file, {})
    if not isinstance(cache, dict):
        cache = {}
    every = int(src.get("every") or 600)
    now = time.time()
    if cache.get("ok_at") and now - cache["ok_at"] < (30 if force else every):
        return _out(cache, False)
    if cache.get("fail_at") and now - cache["fail_at"] < FAIL_BACKOFF:
        err = cache.get("error") or "刚刚失败过"
        return _out(cache, True, err) if cache.get("ok_at") else {"ok": False, "msg": "数据源取不到：" + err}
    try:
        r = _ph.Ctx(pid).http_get(_url(pid, src["url"]), timeout=15)
        if not r.get("ok"):
            raise ValueError(r.get("error") or "数据源返回 %s" % r.get("status"))
        data = parse(src, r["text"])
        if data is None:
            raise ValueError("按 path 没取到数据")
        if len(json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")) > _ph.RESULT_MAX:
            raise ValueError("数据超过 256KB，调小 max 或用 path/fields 只取要的部分")
        data = json.loads(json.dumps(data, ensure_ascii=False, default=str))
        cache = {"ok_at": int(time.time()), "data": data}
        _ph._write_json(cache_file, cache)
        return _out(cache, False)
    except SettingMissing as ex:
        return {"ok": False, "msg": str(ex)}
    except Exception as ex:
        err = "%s：%s" % (type(ex).__name__, str(ex)[:200])
        _ph._plog(pid, "数据源出错 " + err)
        cache.update({"fail_at": int(time.time()), "error": err})
        try:
            _ph._write_json(cache_file, cache)
        except Exception:
            pass
        if cache.get("ok_at"):
            return _out(cache, True, err)
        return {"ok": False, "msg": "数据源取不到：" + err}


def _out(cache, stale, err=""):
    data = cache.get("data")
    out = {"ok": True, "items" if isinstance(data, list) else "data": data,
           "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(cache["ok_at"]))}
    if stale:
        out.update({"stale": True, "msg": "这次没取到，显示的是上次的数据（%s）" % err})
    return out


from urllib.parse import quote as urllib_quote  # noqa: E402
