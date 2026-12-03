"""口令、会话、登录限流。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math

from wbcore.config import STATE_CHOWN_HINT, STATE_DIR


# ---- 口令与会话 ----
# auth.json 只存口令的 PBKDF2 哈希；会话是随机令牌（sessions.json），30 天过期，改口令后全部作废。
AUTH_FILE = os.path.join(STATE_DIR, "auth.json")
SESS_FILE = os.path.join(STATE_DIR, "sessions.json")
SESS_TTL = 30 * 86400
DEFAULT_PASSWORD = "changeme"
_auth_lock = threading.Lock()


def _hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), bytes.fromhex(salt), 200_000).hex()
    return {"salt": salt, "hash": h}


def _write_private(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _load_auth():
    try:
        with open(AUTH_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("salt") and d.get("hash"):
            return d
    except FileNotFoundError:
        pass
    except OSError as e:
        # 文件在但读不了（多半是属主不对）：绝不能当成「没有口令」去重置成默认口令
        raise SystemExit("[workbench] 启动失败：%s 读不了（%s）。容器版以 uid/gid 10001 运行，"
                         "请在宿主机执行一次 %s 后再启动。" % (AUTH_FILE, e.strerror or e, STATE_CHOWN_HINT))
    except Exception:
        pass
    env = os.environ.get("WB_PASSWORD", "").strip()
    d = _hash_pw(env or DEFAULT_PASSWORD)
    d["is_default"] = not env
    _write_private(AUTH_FILE, d)
    return d


AUTH = _load_auth()
if AUTH.get("is_default"):
    print(f"[workbench] 正在使用默认口令 {DEFAULT_PASSWORD}，登录后会强制先改口令", flush=True)


def check_password(pw):
    h = _hash_pw(pw, AUTH["salt"])["hash"]
    return hmac.compare_digest(h, AUTH["hash"])


def set_password(pw):
    global AUTH
    d = _hash_pw(pw)
    d["is_default"] = False
    with _auth_lock:
        _write_private(AUTH_FILE, d)
        AUTH = d
        _SESSIONS.clear()
        _save_sessions()


def _load_sessions():
    try:
        with open(SESS_FILE, encoding="utf-8") as f:
            d = json.load(f)
        now = time.time()
        return {k: v for k, v in d.items() if v > now}
    except Exception:
        return {}


_SESSIONS = _load_sessions()


def _save_sessions():
    _write_private(SESS_FILE, _SESSIONS)


def new_session():
    tok = secrets.token_urlsafe(32)
    with _auth_lock:
        _SESSIONS[tok] = time.time() + SESS_TTL
        _save_sessions()
    return tok


def drop_session(tok):
    with _auth_lock:
        if _SESSIONS.pop(tok, None):
            _save_sessions()


def session_ok(tok):
    exp = _SESSIONS.get(tok or "")
    return bool(exp and exp > time.time())


# 登录失败限速：同一 IP 10 分钟内错 5 次就锁 10 分钟
_FAILS = {}


def login_blocked(ip):
    now = time.time()
    fails = [t for t in _FAILS.get(ip, []) if now - t < 600]
    _FAILS[ip] = fails
    return len(fails) >= 5


def login_failed(ip):
    _FAILS.setdefault(ip, []).append(time.time())
