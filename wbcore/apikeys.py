"""设置页里的接口密钥：查看、修改、测试、刷新。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math


# ---- 插件包的密钥（在各插件页里查看/修改；老的 /api/settings/keys 等接口照旧可用）----
def api_keys(all_packs=False):
    """插件页里的密钥 = 已启用插件包登记的（同一个 id 多个包登记时合并：改完一起刷新）。
    返回 [(id, 环境变量, 名称, 用途, 去哪拿, 测试地址函数, 刷新函数元组)]。"""
    out, seen = [], {}
    for it in ext.items("api_key", all_packs=all_packs):   # all_packs：没启用的包也能先把密钥填好
        if it["id"] in seen:
            row = seen[it["id"]]
            row[6] = row[6] + tuple(f for f in it["refresh"] if f not in row[6])
            continue
        row = [it["id"], it["env"], it["name"], it["use"], it["where"], it["test_url"], tuple(it["refresh"])]
        seen[it["id"]] = row
        out.append(row)
    return [tuple(r) for r in out]


def api_key_info(all_packs=False):
    out = []
    for kid, env, name, use, where, _t, _r in api_keys(all_packs):
        v = _read_secret(kid, env)
        path = os.path.join(STATE_DIR, kid)
        out.append({"id": kid, "name": name, "use": use, "where": where, "has": bool(v),
                    "masked": (v[:4] + "••••••••" + v[-4:]) if len(v) > 10 else ("••••" if v else ""),
                    "env": bool(os.environ.get(env, "").strip()),
                    "updated": int(os.path.getmtime(path)) if os.path.exists(path) else 0})
    return out


def api_key_save(kid, value):
    if kid not in [k[0] for k in api_keys(True)]:
        raise ValueError("unknown key")
    value = value.strip()
    if len(value) > 500 or any(c in value for c in "\r\n"):
        raise ValueError("格式不对")
    path = os.path.join(STATE_DIR, kid)
    if not value:
        if os.path.exists(path):
            os.remove(path)
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(value + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def api_key_test(kid):
    row = next((k for k in api_keys(True) if k[0] == kid), None)
    if not row or not row[5]:
        return {"ok": False, "msg": "这个密钥不支持测试"}
    url = row[5]()
    v = _read_secret(kid, row[1])
    if not v:
        return {"ok": False, "msg": "还没填"}
    t0 = time.time()
    try:
        _http_json(url, {"Authorization": "Bearer " + v}, timeout=15)
        return {"ok": True, "msg": "连接正常（%.1f 秒）" % (time.time() - t0)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "msg": "令牌无效（401）" if e.code == 401 else "对方返回 %s" % e.code}
    except Exception as e:
        return {"ok": False, "msg": "连不上：%s" % str(e)[:80]}


def api_key_refresh(kid):
    fns = next((k[6] for k in api_keys() if k[0] == kid), ())
    def run():
        for fn in fns:
            try:
                fn(force=True)
            except Exception:
                pass
    threading.Thread(target=run, daemon=True).start()


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.plugins import packs as ext
from wbcore.config import STATE_DIR, _read_secret
from wbcore.remote import _http_json
