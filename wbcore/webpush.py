"""手机/电脑系统通知：标准 Web Push（VAPID + RFC 8291 aes128gcm），iOS 16.4+（主屏幕 PWA）和安卓 Chrome 通用。

只用标准库：P-256（ECDH、ES256 签名）、HKDF、AES-128-GCM 都在本文件里纯 Python 实现，用 RFC 8291 示例和
NIST GCM 向量做单测核对（tests/test_webpush.py）。

- VAPID 密钥第一次用时生成，存 data/push_vapid.json（权限 600），不进日志、不进前端（前端只拿公钥）。
- 订阅存 data/push.json：每台设备一条（endpoint、p256dh、auth、名字、最近一次成功/失败）。
  推送服务回 404/410 表示订阅作废，自动删掉。
- 后台线程每 3 秒看聊天历史文件的变化，不是用户本人发的新消息（Agent 回复、工作台提醒）就推送；
  失败只记在订阅上，不影响聊天。两类可在系统设置里分别开关：提醒（发件人「工作台」）、Agent 消息。
  2026-12-05 只增第三类 mail（邮箱新邮件 / 验证码，邮箱包 packs/mail/notify.py 发之前看它；默认开）。
- 同一会话的通知用同一个 tag / Topic，手机上新的替换旧的，不会一条会话刷满屏。
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from wbcore import util as _util

# ---------------------------------------------------------------- P-256
_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_A = _P - 3
_B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604b
_N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551
_GX = 0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296
_GY = 0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5


def _inv(x, m):
    return pow(x, m - 2, m)


def _jdouble(pt):
    x, y, z = pt
    if not y:
        return (0, 1, 0)
    ysq = y * y % _P
    s = 4 * x * ysq % _P
    zz = z * z % _P
    m = 3 * (x - zz) * (x + zz) % _P          # a = -3
    nx = (m * m - 2 * s) % _P
    ny = (m * (s - nx) - 8 * ysq * ysq) % _P
    nz = 2 * y * z % _P
    return (nx, ny, nz)


def _jadd(p, q):
    if not p[2]:
        return q
    if not q[2]:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1z1, z2z2 = z1 * z1 % _P, z2 * z2 % _P
    u1, u2 = x1 * z2z2 % _P, x2 * z1z1 % _P
    s1, s2 = y1 * z2 * z2z2 % _P, y2 * z1 * z1z1 % _P
    if u1 == u2:
        if s1 != s2:
            return (0, 1, 0)
        return _jdouble(p)
    h = (u2 - u1) % _P
    r = (s2 - s1) % _P
    hh = h * h % _P
    hhh = h * hh % _P
    v = u1 * hh % _P
    nx = (r * r - hhh - 2 * v) % _P
    ny = (r * (v - nx) - s1 * hhh) % _P
    nz = h * z1 * z2 % _P
    return (nx, ny, nz)


def _mul(k, pt):
    """k·P（仿射进、仿射出）；k 在 [1, n)。"""
    if not 0 < k < _N:
        raise ValueError("bad scalar")
    r = (0, 1, 0)
    q = (pt[0], pt[1], 1)
    for bit in bin(k)[2:]:
        r = _jdouble(r)
        if bit == "1":
            r = _jadd(r, q)
    if not r[2]:
        raise ValueError("point at infinity")
    zi = _inv(r[2], _P)
    return (r[0] * zi * zi % _P, r[1] * zi * zi * zi % _P)


def _on_curve(x, y):
    return 0 <= x < _P and 0 <= y < _P and (y * y - (x * x * x + _A * x + _B)) % _P == 0


def _pub_bytes(pt):
    return b"\x04" + pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big")


def _parse_pub(b):
    if len(b) != 65 or b[0] != 4:
        raise ValueError("公钥格式不对")
    x, y = int.from_bytes(b[1:33], "big"), int.from_bytes(b[33:], "big")
    if not _on_curve(x, y):
        raise ValueError("公钥不在曲线上")
    return (x, y)


def gen_key():
    d = secrets.randbelow(_N - 1) + 1
    return d, _mul(d, (_GX, _GY))


def ecdh(d, pub_pt):
    return _mul(d, pub_pt)[0].to_bytes(32, "big")


def _rfc6979_k(d, h1):
    x = d.to_bytes(32, "big")
    h = (int.from_bytes(h1, "big") % _N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        t = int.from_bytes(v, "big")
        if 0 < t < _N:
            return t
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def es256_sign(d, msg):
    """ECDSA P-256 / SHA-256，返回 JWS 用的 r||s（64 字节）。k 按 RFC 6979 确定性生成。"""
    h1 = hashlib.sha256(msg).digest()
    e = int.from_bytes(h1, "big")
    while True:
        k = _rfc6979_k(d, h1)
        r = _mul(k, (_GX, _GY))[0] % _N
        s = _inv(k, _N) * (e + r * d) % _N
        if r and s:
            if s > _N // 2:       # 低 s，兼容严格的校验方
                s = _N - s
            return r.to_bytes(32, "big") + s.to_bytes(32, "big")
        h1 = hashlib.sha256(h1).digest()


def es256_verify(pub_pt, msg, sig):
    """只给测试和自检用。"""
    if len(sig) != 64:
        return False
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    if not (0 < r < _N and 0 < s < _N):
        return False
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = _inv(s, _N)
    u1, u2 = e * w % _N, r * w % _N
    acc = (0, 1, 0)
    if u1:
        g = _mul(u1, (_GX, _GY))
        acc = _jadd(acc, (g[0], g[1], 1))
    q = _mul(u2, pub_pt)
    acc = _jadd(acc, (q[0], q[1], 1))
    if not acc[2]:
        return False
    zi = _inv(acc[2], _P)
    return acc[0] * zi * zi % _P % _N == r


# ---------------------------------------------------------------- AES-128-GCM
_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0b7fd9326363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b27509832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cfd0efaafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2cd0c13ec5f974417c4a77e3d645d197360814fdc222a908846eeb814de5e0bdbe0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08ba78252e1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9ee1f8981169d98e949b1e87e9ce5528df8ca1890dbfe6426841992d0fb054bb16")
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36)


def _xt(a):
    a <<= 1
    return (a ^ 0x11b) if a & 0x100 else a


def _aes_keys(key):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(11)]


def _aes_block(rk, blk):
    s = [blk[i] ^ rk[0][i] for i in range(16)]
    for rnd in range(1, 11):
        s = [_SBOX[b] for b in s]
        s = [s[(i + 4 * (i % 4)) % 16] for i in range(16)]        # ShiftRows（列主序）
        if rnd != 10:
            t = []
            for c in range(4):
                a = s[4 * c:4 * c + 4]
                x = a[0] ^ a[1] ^ a[2] ^ a[3]
                t += [a[0] ^ x ^ _xt(a[0] ^ a[1]), a[1] ^ x ^ _xt(a[1] ^ a[2]),
                      a[2] ^ x ^ _xt(a[2] ^ a[3]), a[3] ^ x ^ _xt(a[3] ^ a[0])]
            s = t
        s = [s[i] ^ rk[rnd][i] for i in range(16)]
    return bytes(s)


_R = 0xe1 << 120


def _gmul(x, y):
    z = 0
    v = x
    for i in range(127, -1, -1):
        if (y >> i) & 1:
            z ^= v
        v = (v >> 1) ^ _R if v & 1 else v >> 1
    return z


def _ghash(h, aad, c):
    def blocks(b):
        for i in range(0, len(b), 16):
            yield int.from_bytes(b[i:i + 16].ljust(16, b"\x00"), "big")
    y = 0
    for blk in list(blocks(aad)) + list(blocks(c)):
        y = _gmul(y ^ blk, h)
    y = _gmul(y ^ ((len(aad) * 8) << 64 | (len(c) * 8)), h)
    return y


def aes128gcm_encrypt(key, nonce, plain, aad=b""):
    """返回 密文 + 16 字节 tag。nonce 必须 12 字节。"""
    if len(key) != 16 or len(nonce) != 12:
        raise ValueError("bad key/nonce")
    rk = _aes_keys(key)
    h = int.from_bytes(_aes_block(rk, b"\x00" * 16), "big")
    j0 = nonce + b"\x00\x00\x00\x01"
    out = bytearray()
    ctr = 2
    for i in range(0, len(plain), 16):
        ks = _aes_block(rk, nonce + ctr.to_bytes(4, "big"))
        ctr += 1
        chunk = plain[i:i + 16]
        out += bytes(a ^ b for a, b in zip(chunk, ks))
    c = bytes(out)
    s = _ghash(h, aad, c)
    tag = (s ^ int.from_bytes(_aes_block(rk, j0), "big")).to_bytes(16, "big")
    return c + tag


# ---------------------------------------------------------------- RFC 8291
def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def b64u_dec(s):
    s = str(s or "").strip().replace("+", "-").replace("/", "_")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _hkdf1(salt, ikm, info, n):
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:n]


def encrypt_payload(plain, ua_pub_b, auth, as_key=None, salt=None, rs=4096):
    """RFC 8291 aes128gcm 单记录。as_key=(私钥 d, 公钥点)、salt 只在测试里固定。"""
    ua_pt = _parse_pub(ua_pub_b)
    if len(auth) != 16:
        raise ValueError("auth 必须 16 字节")
    d, as_pt = as_key or gen_key()
    as_pub = _pub_bytes(as_pt)
    salt = salt or secrets.token_bytes(16)
    secret = ecdh(d, ua_pt)
    ikm = _hkdf1(auth, secret, b"WebPush: info\x00" + ua_pub_b + as_pub, 32)
    cek = _hkdf1(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf1(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    if len(plain) + 1 + 16 > rs:
        raise ValueError("内容太长")
    ct = aes128gcm_encrypt(cek, nonce, plain + b"\x02")
    return salt + rs.to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + ct


# ---------------------------------------------------------------- 存储
_LOCK = threading.RLock()
MAX_SUBS = 20


def _dir():
    p = state_path("data")
    os.makedirs(p, exist_ok=True)
    return p


def _vapid_file():
    return os.path.join(_dir(), "push_vapid.json")


def _store_file():
    return os.path.join(_dir(), "push.json")


def _write_json(path, obj, private=False):
    _util.atomic_write_json(path, obj, mode=0o600 if private else 0o644, fsync=False)


def vapid():
    """(私钥 d, 公钥 65 字节)。没有就生成；文件坏了重新生成（旧订阅会失效，需要设备重新开启）。"""
    with _LOCK:
        try:
            with open(_vapid_file(), encoding="utf-8") as f:
                v = json.load(f)
            d = int.from_bytes(b64u_dec(v["d"]), "big")
            pub = b64u_dec(v["pub"])
            if 0 < d < _N and _pub_bytes(_mul(d, (_GX, _GY))) == pub:
                return d, pub
        except (OSError, ValueError, KeyError, TypeError):
            pass
        d, pt = gen_key()
        pub = _pub_bytes(pt)
        _write_json(_vapid_file(), {"d": b64u(d.to_bytes(32, "big")), "pub": b64u(pub), "at": int(time.time())}, private=True)
        return d, pub


def public_key():
    return b64u(vapid()[1])


DEFAULT_PREFS = {"notify": True, "agent": True, "mail": True}   # mail：2026-12-05 只增（邮箱新邮件推送）


def _load():
    try:
        with open(_store_file(), encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError
    except (OSError, ValueError):
        d = {}
    subs = [s for s in (d.get("subs") or []) if isinstance(s, dict) and s.get("endpoint") and s.get("id")]
    prefs = dict(DEFAULT_PREFS)
    if isinstance(d.get("prefs"), dict):
        prefs.update({k: bool(v) for k, v in d["prefs"].items() if k in DEFAULT_PREFS})
    return {"subs": subs, "prefs": prefs}


def _save(d):
    _write_json(_store_file(), d, private=True)


def prefs():
    """当前开关（2026-12-05，只增）：{"notify", "agent", "mail"}。"""
    with _LOCK:
        return dict(_load()["prefs"])


def _public_sub(s):
    return {"id": s["id"], "label": s.get("label") or "", "created": s.get("created") or 0,
            "host": urllib.parse.urlsplit(s["endpoint"]).hostname or "",
            "last_ok": s.get("last_ok") or 0, "last_err": s.get("last_err") or "", "last_err_at": s.get("last_err_at") or 0}


def status():
    with _LOCK:
        d = _load()
    return {"ok": True, "publicKey": public_key(), "prefs": d["prefs"], "subs": [_public_sub(s) for s in d["subs"]]}


def _clean_sub(sub):
    if not isinstance(sub, dict):
        raise ValueError("订阅格式不对")
    ep = str(sub.get("endpoint") or "")
    u = urllib.parse.urlsplit(ep)
    if u.scheme != "https" or not u.hostname or len(ep) > 2048:
        raise ValueError("推送地址必须是 https")
    keys = sub.get("keys") if isinstance(sub.get("keys"), dict) else {}
    p256dh, auth = b64u_dec(keys.get("p256dh")), b64u_dec(keys.get("auth"))
    _parse_pub(p256dh)
    if len(auth) != 16:
        raise ValueError("auth 长度不对")
    return ep, b64u(p256dh), b64u(auth)


def subscribe(payload):
    if not isinstance(payload, dict):
        raise ValueError("要传 JSON 对象")
    ep, p256dh, auth = _clean_sub(payload.get("subscription"))
    label = re.sub(r"[\x00-\x1f]", "", str(payload.get("label") or ""))[:40] or "未命名设备"
    old_ep = str(payload.get("old_endpoint") or "")
    with _LOCK:
        d = _load()
        subs = [s for s in d["subs"] if s["endpoint"] not in (ep, old_ep)]
        prev = next((s for s in d["subs"] if s["endpoint"] in (ep, old_ep)), None)
        s = {"id": (prev or {}).get("id") or secrets.token_hex(6), "endpoint": ep, "p256dh": p256dh, "auth": auth,
             "label": label if (payload.get("label") or not prev) else prev.get("label", label),
             "created": (prev or {}).get("created") or int(time.time())}
        subs.append(s)
        d["subs"] = subs[-MAX_SUBS:]
        _save(d)
    return _public_sub(s)


def unsubscribe(payload):
    sid = str((payload or {}).get("id") or "")
    ep = str((payload or {}).get("endpoint") or "")
    with _LOCK:
        d = _load()
        n = len(d["subs"])
        d["subs"] = [s for s in d["subs"] if not ((sid and s["id"] == sid) or (ep and s["endpoint"] == ep))]
        _save(d)
    return n - len(d["subs"])


def set_prefs(payload):
    with _LOCK:
        d = _load()
        for k in DEFAULT_PREFS:
            if isinstance((payload or {}).get(k), bool):
                d["prefs"][k] = payload[k]
        _save(d)
        return d["prefs"]


# ---------------------------------------------------------------- 发送
def _vapid_header(endpoint):
    d, pub = vapid()
    u = urllib.parse.urlsplit(endpoint)
    sub = os.environ.get("WB_VAPID_SUB", "").strip()
    if not sub:
        try:
            pu = public_url()
        except Exception:
            pu = ""
        sub = pu if str(pu).startswith("https://") else "mailto:webpush@workbench.invalid"
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claim = b64u(json.dumps({"aud": "%s://%s" % (u.scheme, u.netloc), "exp": int(time.time()) + 12 * 3600, "sub": sub},
                            separators=(",", ":")).encode())
    sig = es256_sign(d, (head + "." + claim).encode())
    return "vapid t=%s.%s.%s, k=%s" % (head, claim, b64u(sig), b64u(pub))


def _topic(tag):
    t = re.sub(r"[^A-Za-z0-9_-]", "", str(tag or ""))[:32]
    return t or None


def _post(sub, body, urgency, topic, opener=None):
    headers = {"TTL": "86400", "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
               "Urgency": urgency, "Authorization": _vapid_header(sub["endpoint"])}
    if topic:
        headers["Topic"] = topic
    req = urllib.request.Request(sub["endpoint"], data=body, headers=headers, method="POST")
    try:
        with (opener.open if opener else urllib.request.urlopen)(req, timeout=15) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        try:
            msg = e.read(300).decode("utf-8", "replace")
        except Exception:
            msg = ""
        return e.code, msg
    except Exception as e:
        return 0, str(e)[:200]


SENDER = None    # 测试替换：fn(sub, body, urgency, topic) -> (status, msg)


def send(title, body="", url="/", tag="wb", urgency="normal", only=None, exclude=None):
    """发给全部（或 only 指定 id 的）设备；返回每台的结果。404/410 自动删订阅。
    exclude（2026-11-29 剪贴板新增，只增）：跳过推送地址等于它的那台（发送设备自己）。"""
    data = json.dumps({"title": str(title or "工作台")[:80], "body": str(body or "")[:600], "url": url if str(url).startswith("/") else "/",
                       "tag": str(tag or "wb")[:64], "ts": int(time.time())}, ensure_ascii=False).encode("utf-8")
    while len(data) > 3000:      # 中文按 UTF-8 截短，留出加密开销
        body = str(body)[:max(0, len(str(body)) - 100)]
        data = json.dumps({"title": str(title or "工作台")[:80], "body": body, "url": url, "tag": str(tag)[:64]}, ensure_ascii=False).encode("utf-8")
    with _LOCK:
        subs = [s for s in _load()["subs"] if (not only or s["id"] == only) and not (exclude and s["endpoint"] == exclude)]
    results, dead, upd = [], [], {}
    for s in subs:
        try:
            enc = encrypt_payload(data, b64u_dec(s["p256dh"]), b64u_dec(s["auth"]))
            st, msg = (SENDER or _post)(s, enc, urgency, _topic(tag))
        except Exception as e:
            st, msg = 0, "加密失败：%s" % str(e)[:120]
        ok = 200 <= st < 300
        if st in (404, 410):
            dead.append(s["id"])
        upd[s["id"]] = ok, ("" if ok else ("HTTP %s %s" % (st, msg)).strip()[:200])
        results.append({"id": s["id"], "label": s.get("label") or "", "ok": ok, "status": st,
                        "removed": st in (404, 410), "msg": upd[s["id"]][1]})
    if subs:
        with _LOCK:
            d = _load()
            now = int(time.time())
            for s in d["subs"]:
                if s["id"] in upd:
                    ok, err = upd[s["id"]]
                    if ok:
                        s["last_ok"], s["last_err"] = now, ""
                    else:
                        s["last_err"], s["last_err_at"] = err, now
            d["subs"] = [s for s in d["subs"] if s["id"] not in dead]
            _save(d)
    return results


def has_subs():
    with _LOCK:
        return bool(_load()["subs"])


def _conv_name(conv):
    try:
        for a in CHAT_AGENTS:
            if a[0] == conv:
                return a[1]
        for g in groups_load():
            if g.get("id") == conv:
                return g.get("name") or conv
    except Exception:
        pass
    return conv


def _msg_text(m):
    t = str(m.get("text") or "").strip()
    if not t and m.get("image"):
        t = "[图片]"
    if not t and isinstance(m.get("file"), dict):
        t = "[文件] " + str(m["file"].get("name") or "")
    return t


def build_chat_push(conv, new_msgs, prefs):
    """一个会话的若干条新消息 -> (title, body, url, tag, urgency) 或 None。按类别开关过滤。"""
    msgs = []
    for m in new_msgs:
        sender = str(m.get("from") or "")
        if not sender or sender == "user":
            continue
        is_notice = sender == NOTIFY_SENDER
        if not prefs.get("notify" if is_notice else "agent", True):
            continue
        if _msg_text(m):
            msgs.append(m)
    if not msgs:
        return None
    last = msgs[-1]
    sender = str(last.get("from"))
    text = _msg_text(last)
    if sender == NOTIFY_SENDER:
        lines = text.split("\n", 1)
        title = re.sub(r"^【工作台】", "", lines[0]).strip()[:60] or "工作台"
        body = lines[1] if len(lines) > 1 else ("" if len(lines[0]) <= 60 else lines[0])
        urgency = "high"
    else:
        name = _conv_name(sender)
        title = name if sender == conv else "%s · %s" % (_conv_name(conv), name)
        body = text
        urgency = "normal"
    if len(msgs) > 1:
        body = "（%d 条新消息）%s" % (len(msgs), body)
    url = "/?mode=agent&a=" + urllib.parse.quote(str(conv), safe="")
    tag = "c-" + re.sub(r"[^A-Za-z0-9_-]", "", str(conv))[:28]
    return title, body, url, tag, urgency


# ---- 聊天监视：看 chat/history/*.json 的变化，不是用户本人发的新消息就推 ----
# 用监视而不是在 chat_append 里挂钩：本机 Agent 用 chat-helper.py 直接写文件，也要能推到。
# 推过到哪条记在 data/push_seen.json；第一次运行只记下现有的不推；超过 10 分钟的旧消息不推（防恢复备份时刷屏）。
SCAN_EVERY = 3
MAX_AGE = 600
_mtimes = {}


def _seen_file():
    return os.path.join(_dir(), "push_seen.json")


def scan_once(now=None, push=None):
    """扫一遍；返回这次发出的推送个数。push(title, body, url, tag, urgency) 测试可替换。"""
    now = now or time.time()
    hist = CHAT_HISTORY_DIR
    try:
        names = [n[:-5] for n in os.listdir(hist) if n.endswith(".json")]
    except OSError:
        return 0
    with _LOCK:
        try:
            with open(_seen_file(), encoding="utf-8") as f:
                seen = json.load(f)
            first = not isinstance(seen, dict)
        except (OSError, ValueError):
            seen, first = None, True
        if first:
            seen = {}
        live = has_subs()
        prefs = _load()["prefs"]
    changed, sent = first, 0
    for conv in names:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", conv):
            continue
        try:
            mt = os.path.getmtime(os.path.join(hist, conv + ".json"))
        except OSError:
            continue
        if _mtimes.get(conv) == mt and conv in seen:
            continue
        _mtimes[conv] = mt
        msgs = [m for m in chat_load(conv) if isinstance(m, dict) and isinstance(m.get("id"), int)]
        mx = max([m["id"] for m in msgs] or [0])
        last = seen.get(conv)
        if first or not isinstance(last, int) or last > mx:
            # 第一次 / 新会话 / 记录比文件新（历史被清空过）：新会话只推最近 MAX_AGE 内的，其余只记下
            if first or (isinstance(last, int) and last > mx):
                seen[conv] = mx
                changed = True
                continue
            last = 0
        new = [m for m in msgs if m["id"] > last and now - float(m.get("ts") or 0) <= MAX_AGE]
        if mx != last:
            seen[conv] = mx
            changed = True
        if live and new:
            p = build_chat_push(conv, new, prefs)
            if p:
                (push or _safe_send)(*p)
                sent += 1
    if changed:
        with _LOCK:
            _write_json(_seen_file(), seen, private=True)
    return sent


def _scan_loop():
    while True:
        try:
            scan_once()
        except Exception as e:
            print("[push] 聊天监视出错：%r" % e, flush=True)
        time.sleep(SCAN_EVERY)


_started = []


def start():
    if _started:
        return
    _started.append(1)
    threading.Thread(target=_scan_loop, daemon=True, name="webpush-scan").start()


def _safe_send(*a):
    try:
        send(*a)
    except Exception as e:
        print("[push] 推送出错：%r" % e, flush=True)


# ---- 跨模块引用（放文件末尾，运行时才用）----
from wbcore.config import NOTIFY_SENDER, state_path  # noqa: E402
from wbcore.chat import CHAT_AGENTS, CHAT_HISTORY_DIR, chat_load, groups_load  # noqa: E402
from wbcore.agent import public_url  # noqa: E402


# ---- 内核能力 notify.push（2026-11-28，联动第二期）：给联动规则发手机通知 ----
PUSH_URL_RE = re.compile(r"/(?!/)[^\s\\\x00-\x1f\x7f]{0,499}\Z")

def _cap_notify(args, ctx):
    if ctx.agent:   # Agent 的消息本来就会推到手机；此能力只给联动规则使用
        raise PermissionError("notify.push 不给 Agent 直接调用（你的聊天回复本来就会推送到用户手机）")
    url = args.get("url") or "/"
    if not PUSH_URL_RE.fullmatch(url):
        raise ValueError("url 只能是站内地址（/ 开头，不是 //）")
    title = re.sub(r"[\x00-\x1f\x7f]", " ", args["title"]).strip()
    if not title:
        raise ValueError("title 必填")
    body = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", args.get("body") or "")
    tag = "wb-" + re.sub(r"[^A-Za-z0-9_.-]", "", str(ctx.caller).replace(":", "-"))[:40]
    if not has_subs():
        return {"ok": True, "sent": 0, "msg": "还没有设备开启手机通知（系统设置 → 手机通知）"}
    res = send(title, body, url, tag)
    ok = sum(1 for r in res if r["ok"])
    if res and not ok:
        return 502, {"ok": False, "sent": 0, "msg": "推送服务都没收下：%s" % (res[0].get("msg") or "")[:120]}
    return {"ok": True, "sent": ok}


from wbcore.plugins import capabilities as _caps  # noqa: E402
_caps.register("notify.push", _cap_notify, _caps.CORE, mode="write", label="手机通知", timeout=20, agent=False,
               meta={"rule_action": True},
               desc="给用户已开启通知的手机/电脑发一条系统通知（Web Push）；联动规则常用",
               schema={"title": {"type": "string", "required": True, "max": 80, "desc": "标题，≤80 字"},
                       "body": {"type": "string", "max": 600, "desc": "正文，≤600 字，可省"},
                       "url": {"type": "string", "max": 500, "desc": "点开去的站内地址（/ 开头），可省=首页"}})
