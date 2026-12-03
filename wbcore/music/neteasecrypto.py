"""网易云音乐接口加密（纯 Python 标准库，2026-11-30）：AES-128（ECB / CBC，PKCS7）、无填充 RSA、MD5，
以及在它们之上的 weapi / eapi / linuxapi 三种请求体格式。

为什么自己写：工作台只用标准库（Python 3.9），不引 pycryptodome；hashlib.md5 在 FIPS 模式的系统上可能被禁用，
这里的 MD5 只用来算 eapi 的校验串（不是安全用途），所以也自己实现，单测和 hashlib / RFC 1321 对照。

参考（只学协议格式，代码是自己按 FIPS-197 / RFC 1321 写的，没有照抄）：
- NeteaseCloudMusicApi（Binaryify，MIT；现由 NeteaseCloudMusicApiEnhanced/api-enhanced 维护）util/crypto.js：
  weapi = AES-CBC(AES-CBC(json, 预置密钥), 16 位随机密钥) + 随机密钥倒序后做无填充 RSA；
  eapi = AES-ECB("<路径>-36cd479b6b5-<json>-36cd479b6b5-<md5('nobody<路径>use<json>md5forencrypt')>") 转大写十六进制；
  linuxapi = AES-ECB(json{method,url,params}) 转大写十六进制。
- pyncm（mos9527，Apache-2.0）utils/crypto.py：同样的三种格式，RSA 用 pow() 模幂。
密钥、IV、RSA 公钥都是网易云网页/客户端里公开的常量（各开源实现一致），不是秘密。

性能：纯 Python AES 每块约几十微秒，请求体通常几百字节到几 KB，可以忽略；响应默认不加密（e_r=false），不用解。
"""
import base64
import json
import math
import secrets
import struct

# ---------------------------------------------------------------- 常量（网易云公开的）
WEAPI_PRESET_KEY = b"0CoJUm6Qyw8W8jud"
WEAPI_IV = b"0102030405060708"
EAPI_KEY = b"e82ckenh8dichen8"
LINUXAPI_KEY = b"rFgB&h#%2?^eDg:Q"
EAPI_SEP = "-36cd479b6b5-"
# weapi 的 RSA 公钥（1024 位，e = 65537）。和 api-enhanced util/crypto.js 里 PEM 解出来的模数一致（单测核对）。
RSA_MODULUS = int(
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e417629ec4ee341f56"
    "135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424d813cfe4875d3e82047b97"
    "ddef52741d546b8e289dc6935b3ece0462db0a22b8e7", 16)
RSA_EXPONENT = 65537
BASE62 = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


# ---------------------------------------------------------------- AES-128（FIPS-197）
def _xtime(a):
    a <<= 1
    return (a ^ 0x11B) if a & 0x100 else a


def _gmul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _build_sbox():
    """按定义算 S 盒：GF(2^8) 求逆（0 映射到 0）再做仿射变换（常数 0x63）。"""
    inv = [0] * 256
    for x in range(1, 256):
        for y in range(1, 256):
            if _gmul(x, y) == 1:
                inv[x] = y
                break
    sbox = [0] * 256
    for x in range(256):
        b = inv[x]
        s = b
        for k in range(1, 5):
            s ^= ((b << k) | (b >> (8 - k))) & 0xFF
        sbox[x] = s ^ 0x63
    isbox = [0] * 256
    for x, s in enumerate(sbox):
        isbox[s] = x
    return sbox, isbox


SBOX, INV_SBOX = _build_sbox()
_M2 = [_gmul(x, 2) for x in range(256)]
_M3 = [_gmul(x, 3) for x in range(256)]
_M9 = [_gmul(x, 9) for x in range(256)]
_M11 = [_gmul(x, 11) for x in range(256)]
_M13 = [_gmul(x, 13) for x in range(256)]
_M14 = [_gmul(x, 14) for x in range(256)]


def _expand_key(key):
    """AES-128 密钥扩展 -> 11 个轮密钥（每个 16 字节的 list）。"""
    if len(key) != 16:
        raise ValueError("AES-128 需要 16 字节密钥")
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(11)]


# 状态按列存：s[c*4 + r]（和输入字节顺序一致）
_SHIFT = [(c * 4 + r + r * 4) % 16 for c in range(4) for r in range(4)]          # 第 r 行左移 r 列
_ISHIFT = [0] * 16
for _i, _j in enumerate(_SHIFT):
    _ISHIFT[_j] = _i


class AES128(object):
    def __init__(self, key):
        self._rk = _expand_key(bytes(key))

    def encrypt_block(self, block):
        rk = self._rk
        s = [b ^ k for b, k in zip(block, rk[0])]
        for rnd in range(1, 11):
            s = [SBOX[s[_SHIFT[i]]] for i in range(16)]              # SubBytes + ShiftRows
            if rnd != 10:                                              # MixColumns
                m = []
                for c in range(0, 16, 4):
                    a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                    m += [_M2[a0] ^ _M3[a1] ^ a2 ^ a3, a0 ^ _M2[a1] ^ _M3[a2] ^ a3,
                          a0 ^ a1 ^ _M2[a2] ^ _M3[a3], _M3[a0] ^ a1 ^ a2 ^ _M2[a3]]
                s = m
            k = rk[rnd]
            s = [s[i] ^ k[i] for i in range(16)]
        return bytes(s)

    def decrypt_block(self, block):
        rk = self._rk
        s = [b ^ k for b, k in zip(block, rk[10])]
        for rnd in range(9, -1, -1):
            s = [INV_SBOX[s[_ISHIFT[i]]] for i in range(16)]          # InvShiftRows + InvSubBytes
            k = rk[rnd]
            s = [s[i] ^ k[i] for i in range(16)]
            if rnd != 0:                                               # InvMixColumns
                m = []
                for c in range(0, 16, 4):
                    a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                    m += [_M14[a0] ^ _M11[a1] ^ _M13[a2] ^ _M9[a3], _M9[a0] ^ _M14[a1] ^ _M11[a2] ^ _M13[a3],
                          _M13[a0] ^ _M9[a1] ^ _M14[a2] ^ _M11[a3], _M11[a0] ^ _M13[a1] ^ _M9[a2] ^ _M14[a3]]
                s = m
        return bytes(s)


def pkcs7_pad(data, bs=16):
    n = bs - len(data) % bs
    return bytes(data) + bytes([n]) * n


def pkcs7_unpad(data, bs=16):
    if not data or len(data) % bs:
        raise ValueError("密文长度不对")
    n = data[-1]
    if not 1 <= n <= bs or data[-n:] != bytes([n]) * n:
        raise ValueError("填充不对")
    return data[:-n]


def aes_ecb_encrypt(data, key, pad=True):
    c = AES128(key)
    data = pkcs7_pad(data) if pad else bytes(data)
    return b"".join(c.encrypt_block(data[i:i + 16]) for i in range(0, len(data), 16))


def aes_ecb_decrypt(data, key, unpad=True):
    c = AES128(key)
    out = b"".join(c.decrypt_block(data[i:i + 16]) for i in range(0, len(data), 16))
    return pkcs7_unpad(out) if unpad else out


def aes_cbc_encrypt(data, key, iv, pad=True):
    c = AES128(key)
    data = pkcs7_pad(data) if pad else bytes(data)
    prev, out = bytes(iv), []
    for i in range(0, len(data), 16):
        prev = c.encrypt_block(bytes(a ^ b for a, b in zip(data[i:i + 16], prev)))
        out.append(prev)
    return b"".join(out)


def aes_cbc_decrypt(data, key, iv, unpad=True):
    c = AES128(key)
    prev, out = bytes(iv), []
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        out.append(bytes(a ^ b for a, b in zip(c.decrypt_block(blk), prev)))
        prev = blk
    out = b"".join(out)
    return pkcs7_unpad(out) if unpad else out


# ---------------------------------------------------------------- MD5（RFC 1321）
_MD5_K = [int(abs(math.sin(i + 1)) * 2 ** 32) & 0xFFFFFFFF for i in range(64)]
_MD5_S = [7, 12, 17, 22] * 4 + [5, 9, 14, 20] * 4 + [4, 11, 16, 23] * 4 + [6, 10, 15, 21] * 4


def _rotl(x, n):
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def md5(data):
    """-> 16 字节摘要。"""
    data = bytes(data)
    msg = data + b"\x80" + b"\x00" * ((55 - len(data)) % 64) + struct.pack("<Q", (len(data) * 8) & 0xFFFFFFFFFFFFFFFF)
    a0, b0, c0, d0 = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476
    for off in range(0, len(msg), 64):
        m = struct.unpack("<16I", msg[off:off + 64])
        a, b, c, d = a0, b0, c0, d0
        for i in range(64):
            if i < 16:
                f, g = (b & c) | (~b & d), i
            elif i < 32:
                f, g = (d & b) | (~d & c), (5 * i + 1) % 16
            elif i < 48:
                f, g = b ^ c ^ d, (3 * i + 5) % 16
            else:
                f, g = c ^ (b | (~d & 0xFFFFFFFF)), (7 * i) % 16
            f = (f + a + _MD5_K[i] + m[g]) & 0xFFFFFFFF
            a, d, c = d, c, b
            b = (b + _rotl(f, _MD5_S[i])) & 0xFFFFFFFF
        a0, b0, c0, d0 = (a0 + a) & 0xFFFFFFFF, (b0 + b) & 0xFFFFFFFF, (c0 + c) & 0xFFFFFFFF, (d0 + d) & 0xFFFFFFFF
    return struct.pack("<4I", a0, b0, c0, d0)


def md5_hex(data):
    return md5(data).hex()


# ---------------------------------------------------------------- RSA（无填充，教科书式）
def rsa_nopad_hex(data, n=RSA_MODULUS, e=RSA_EXPONENT):
    """明文字节按大端整数做 m^e mod n，输出 256 位十六进制（小写，左补 0）。"""
    m = int.from_bytes(bytes(data), "big")
    return format(pow(m, e, n), "x").zfill(256)


# ---------------------------------------------------------------- 网易云三种请求体
def dumps(obj):
    """和 JS 的 JSON.stringify 一样：紧凑、不转义中文。"""
    return obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def random_key(n=16):
    return "".join(secrets.choice(BASE62) for _ in range(n))


def weapi(obj, secret=None):
    """-> {"params": base64, "encSecKey": 256 位 hex}。secret 只给测试固定用。"""
    secret = (secret or random_key()).encode("ascii")
    if len(secret) != 16:
        raise ValueError("weapi 密钥要 16 字节")
    text = dumps(obj).encode("utf-8")
    first = base64.b64encode(aes_cbc_encrypt(text, WEAPI_PRESET_KEY, WEAPI_IV))
    params = base64.b64encode(aes_cbc_encrypt(first, secret, WEAPI_IV)).decode("ascii")
    return {"params": params, "encSecKey": rsa_nopad_hex(secret[::-1])}


def weapi_decrypt(params, secret):
    """测试和排错用：已知随机密钥时还原 weapi 明文。"""
    first = aes_cbc_decrypt(base64.b64decode(params), secret.encode("ascii") if isinstance(secret, str) else secret, WEAPI_IV)
    return aes_cbc_decrypt(base64.b64decode(first), WEAPI_PRESET_KEY, WEAPI_IV).decode("utf-8")


def eapi(path, obj):
    """path 是 /api/… 形式（不是 /eapi/）。-> {"params": 大写 hex}。"""
    text = dumps(obj)
    digest = md5_hex(("nobody%suse%smd5forencrypt" % (path, text)).encode("utf-8"))
    data = (path + EAPI_SEP + text + EAPI_SEP + digest).encode("utf-8")
    return {"params": aes_ecb_encrypt(data, EAPI_KEY).hex().upper()}


def eapi_decrypt_request(params_hex):
    """-> (path, text, digest_ok)。测试 / 排错用。"""
    plain = aes_ecb_decrypt(bytes.fromhex(params_hex), EAPI_KEY).decode("utf-8")
    path, text, digest = plain.split(EAPI_SEP, 2)
    return path, text, digest == md5_hex(("nobody%suse%smd5forencrypt" % (path, text)).encode("utf-8"))


def eapi_decrypt_response(raw):
    """e_r=true 时的响应解密（bytes 或 hex 文本）-> 明文 bytes。默认不开 e_r，留作排错。"""
    if isinstance(raw, str):
        raw = bytes.fromhex(raw.strip())
    return aes_ecb_decrypt(raw, EAPI_KEY)


def linuxapi(obj):
    return {"eparams": aes_ecb_encrypt(dumps(obj).encode("utf-8"), LINUXAPI_KEY).hex().upper()}
