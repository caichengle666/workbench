"""网易云内置直连的加密与二维码（纯 Python）：
AES-128 用 FIPS-197 附录 B / C.1 和 NIST SP 800-38A（ECB、CBC）标准向量；MD5 用 RFC 1321 附录 A.5 测试集 + hashlib 随机对照；
RSA 模数和 NeteaseCloudMusicApi（api-enhanced util/crypto.js）里公开 PEM 解出来的一致；
weapi / eapi 的输出与 Node.js（OpenSSL）按 api-enhanced 写法算出的结果逐字节一致（向量见下，2026-11-30 用 node 18 算的），
并能解回原文、eapi 校验串正确；二维码结构正确，装了 qrcode / opencv 时再和第三方实现逐模块比对、解码回原文。"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import base64
import hashlib
import json
import os
import random
import unittest

from wbcore.music import neteasecrypto as C
from wbcore.music import qrcode as Q

NCM_PEM = ("MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDgtQn2JZ34ZC28NWYpAUd98iZ37BUrX/aKzmFbt7clFSs6sXqHauqKWqdtLkF2KexO40H1YTX8"
           "z2lSgBBOAxLsvaklV8k4cBFK9snQXE9/DDaFt6Rr7iVZMldczhC0JNgTz+SHXT6CBHuX3e9SdB1Ua44oncaTWz7OBGLbCiK45wIDAQAB")
# Node.js crypto（OpenSSL AES）+ BigInt 模幂按 api-enhanced 的写法算出来的
NODE_WEAPI = {"params": "VZUDH3rL02SyZ3cBQfNlO+YntE3FxZrJqO1DpjFFwIY=",
              "encSecKey": "d15a1683c992095d0c234c19966605c5c5964911268bbeda8cb8d08d834913e59d53b32358903a121b5fca784c1f5ae4"
                           "4951fd02524df58ecc98e52cc7cf8689b42c2e93ddf05b0592512d87f5960467e2f086c018849d76014d323500e30f13"
                           "ef4cafbb0cf5a66731a3f1776c75ca35d0062dac70a3e33245afabcf47938487"}
NODE_EAPI = ("2B5D64177AA6460FBAA3DCB1285E28954BBB4F7556E09B0FB25750F12398BB5061D31369B8FFA4BFF59E3B4A9103C9EFD9B22F27D01CA0B9"
             "0677BB0A11E4D15EC1D03ADD39D97CE3243621D4268DB5639DC76598E4DF1BF29744A311591ED98F1E87D6C3241813AA46F977AE35D91067")


def _der_rsa_modulus(b64):
    """SubjectPublicKeyInfo DER -> (n, e)，只为单测核对常量。"""
    der = base64.b64decode(b64)
    ints, i = [], 0

    def read_len(i):
        n = der[i]
        if n < 0x80:
            return n, i + 1
        k = n & 0x7F
        return int.from_bytes(der[i + 1:i + 1 + k], "big"), i + 1 + k
    while i < len(der):
        tag = der[i]
        ln, j = read_len(i + 1)
        if tag == 0x02:
            ints.append(int.from_bytes(der[j:j + ln], "big"))
            i = j + ln
        elif tag == 0x03:
            i = j + 1            # BIT STRING：跳过「未用位数」字节，往里读
        elif tag in (0x30,):
            i = j
        else:
            i = j + ln
    return ints[0], ints[1]


class AESTest(unittest.TestCase):
    def test_fips197_vectors(self):
        c = C.AES128(bytes(range(16)))
        ct = c.encrypt_block(bytes.fromhex("00112233445566778899aabbccddeeff"))
        self.assertEqual(ct.hex(), "69c4e0d86a7b0430d8cdb78070b4c55a")           # FIPS-197 C.1
        self.assertEqual(c.decrypt_block(ct).hex(), "00112233445566778899aabbccddeeff")
        c = C.AES128(bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"))
        self.assertEqual(c.encrypt_block(bytes.fromhex("3243f6a8885a308d313198a2e0370734")).hex(),
                         "3925841d02dc09fbdc118597196a0b32")                       # FIPS-197 附录 B

    def test_sbox_known_entries(self):
        self.assertEqual((C.SBOX[0x00], C.SBOX[0x01], C.SBOX[0x53], C.SBOX[0xFF]), (0x63, 0x7C, 0xED, 0x16))
        self.assertEqual(sorted(C.SBOX), list(range(256)))
        self.assertTrue(all(C.INV_SBOX[C.SBOX[x]] == x for x in range(256)))

    def test_sp800_38a_ecb_cbc(self):
        key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
        pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
        self.assertEqual(C.aes_ecb_encrypt(pt, key, pad=False).hex(),
                         "3ad77bb40d7a3660a89ecaf32466ef97f5d3d58503b9699de785895a96fdbaaf")      # F.1.1
        iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        ct = C.aes_cbc_encrypt(pt, key, iv, pad=False)
        self.assertEqual(ct.hex(), "7649abac8119b246cee98e9b12e9197d5086cb9b507219ee95db113a917678b2")   # F.2.1
        self.assertEqual(C.aes_cbc_decrypt(ct, key, iv, unpad=False), pt)
        self.assertEqual(C.aes_ecb_decrypt(C.aes_ecb_encrypt(pt, key, pad=False), key, unpad=False), pt)

    def test_pkcs7(self):
        self.assertEqual(C.pkcs7_pad(b""), b"\x10" * 16)
        self.assertEqual(C.pkcs7_pad(b"abc"), b"abc" + b"\x0d" * 13)
        self.assertEqual(len(C.pkcs7_pad(b"x" * 16)), 32)
        for n in range(40):
            data = os.urandom(n)
            self.assertEqual(C.pkcs7_unpad(C.pkcs7_pad(data)), data)
            key, iv = os.urandom(16), os.urandom(16)
            self.assertEqual(C.aes_cbc_decrypt(C.aes_cbc_encrypt(data, key, iv), key, iv), data)
            self.assertEqual(C.aes_ecb_decrypt(C.aes_ecb_encrypt(data, key), key), data)
        for bad in (b"", b"x" * 15, b"x" * 15 + b"\x00", b"x" * 14 + b"\x01\x02", b"x" * 15 + b"\x11"):
            with self.assertRaises(ValueError):
                C.pkcs7_unpad(bad)
        with self.assertRaises(ValueError):
            C.AES128(b"short")


class MD5Test(unittest.TestCase):
    def test_rfc1321_suite(self):
        for msg, want in ((b"", "d41d8cd98f00b204e9800998ecf8427e"), (b"a", "0cc175b9c0f1b6a831c399e269772661"),
                          (b"abc", "900150983cd24fb0d6963f7d28e17f72"),
                          (b"message digest", "f96b697d7cb7938d525a2f31aaf161d0"),
                          (b"abcdefghijklmnopqrstuvwxyz", "c3fcd3d76192e4007dfb496cca67e13b"),
                          (b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", "d174ab98d277d9f5a5611c2c9f419d9f"),
                          (b"1234567890" * 8, "57edf4a22be3c955ac49da2e2107b67a")):
            self.assertEqual(C.md5_hex(msg), want, msg)

    def test_matches_hashlib(self):
        rnd = random.Random(7)
        for n in list(range(0, 130)) + [1000, 4097]:
            data = bytes(rnd.randrange(256) for _ in range(n))
            self.assertEqual(C.md5_hex(data), hashlib.md5(data).hexdigest(), n)


class RSATest(unittest.TestCase):
    def test_modulus_matches_ncm_pem(self):
        n, e = _der_rsa_modulus(NCM_PEM)
        self.assertEqual((n, e), (C.RSA_MODULUS, C.RSA_EXPONENT))
        self.assertEqual(n.bit_length(), 1024)

    def test_nopad(self):
        self.assertEqual(C.rsa_nopad_hex(b"\x01"), "0" * 255 + "1")              # 1^e = 1，左补 0 到 256 位
        self.assertEqual(C.rsa_nopad_hex(b"\x02", n=3233, e=17), format(pow(2, 17, 3233), "x").zfill(256))
        h = C.rsa_nopad_hex(b"abcdefghijklmnop")
        self.assertRegex(h, r"^[0-9a-f]{256}$")


class FormatTest(unittest.TestCase):
    def test_weapi_matches_node(self):
        out = C.weapi({"s": "hello"}, secret="abcdefghijklmnop")
        self.assertEqual(out, NODE_WEAPI)
        self.assertEqual(C.weapi_decrypt(out["params"], "abcdefghijklmnop"), '{"s":"hello"}')

    def test_weapi_random_key_and_roundtrip(self):
        seen = set()
        for _ in range(5):
            k = C.random_key()
            self.assertRegex(k, r"^[A-Za-z0-9]{16}$")
            seen.add(k)
            obj = {"s": "周杰伦", "limit": 30, "csrf_token": ""}
            out = C.weapi(obj, secret=k)
            self.assertRegex(out["encSecKey"], r"^[0-9a-f]{256}$")
            self.assertEqual(out["encSecKey"], C.rsa_nopad_hex(k[::-1].encode()))
            self.assertEqual(json.loads(C.weapi_decrypt(out["params"], k)), obj)
            base64.b64decode(out["params"], validate=True)
        self.assertEqual(len(seen), 5)
        with self.assertRaises(ValueError):
            C.weapi({}, secret="short")

    def test_eapi_matches_node(self):
        out = C.eapi("/api/cloudsearch/pc", {"s": "周杰伦", "type": 1})
        self.assertEqual(out, {"params": NODE_EAPI})
        path, text, ok = C.eapi_decrypt_request(out["params"])
        self.assertEqual((path, text, ok), ("/api/cloudsearch/pc", '{"s":"周杰伦","type":1}', True))

    def test_eapi_format(self):
        out = C.eapi("/api/song/enhance/player/url/v1", {"ids": "[1]", "header": {"os": "pc"}, "e_r": False})
        self.assertRegex(out["params"], r"^[0-9A-F]+$")
        self.assertEqual(len(out["params"]) % 32, 0)
        plain = C.aes_ecb_decrypt(bytes.fromhex(out["params"]), C.EAPI_KEY).decode()
        parts = plain.split("-36cd479b6b5-")
        self.assertEqual(parts[0], "/api/song/enhance/player/url/v1")
        self.assertEqual(parts[2], hashlib.md5(("nobody%suse%smd5forencrypt" % (parts[0], parts[1])).encode()).hexdigest())
        # 改一个字节，校验串就对不上
        bad = C.aes_ecb_encrypt(plain.replace('"pc"', '"px"').encode(), C.EAPI_KEY).hex()
        self.assertFalse(C.eapi_decrypt_request(bad)[2])

    def test_eapi_response_and_linuxapi(self):
        body = b'{"code":200}'
        self.assertEqual(C.eapi_decrypt_response(C.aes_ecb_encrypt(body, C.EAPI_KEY).hex().upper()), body)
        out = C.linuxapi({"method": "POST", "url": "https://music.163.com/api/x", "params": {}})
        self.assertEqual(json.loads(C.aes_ecb_decrypt(bytes.fromhex(out["eparams"]), C.LINUXAPI_KEY)),
                         {"method": "POST", "url": "https://music.163.com/api/x", "params": {}})

    def test_dumps_like_json_stringify(self):
        self.assertEqual(C.dumps({"a": "中", "b": [1, True, None]}), '{"a":"中","b":[1,true,null]}')
        self.assertEqual(C.dumps('{"x":1}'), '{"x":1}')


class QRTest(unittest.TestCase):
    URL = "https://music.163.com/login?codekey=3aef7035-3f2d-41f0-90d4-7f2c2a226a33"

    def test_structure(self):
        ver, m = Q.matrix(self.URL)
        n = len(m)
        self.assertEqual(n, ver * 4 + 17)
        for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):                 # 三个定位图形
            ring = [m[r0][c0 + i] for i in range(7)] + [m[r0 + 6][c0 + i] for i in range(7)]
            self.assertTrue(all(ring))
            self.assertFalse(m[r0 + 1][c0 + 1])
            self.assertTrue(m[r0 + 3][c0 + 3])
        self.assertEqual([m[6][c] for c in range(8, n - 8)], [c % 2 == 0 for c in range(8, n - 8)])   # 时序图形
        self.assertTrue(m[n - 8][8])                                          # 固定暗模块
        # 格式信息：两份一致，BCH 校验通过，纠错等级 M
        bits1 = [m[i][8] for i in range(6)] + [m[7][8], m[8][8], m[8][7]] + [m[8][14 - i] for i in range(9, 15)]
        bits2 = [m[8][n - 1 - i] for i in range(8)] + [m[n - 15 + i][8] for i in range(8, 15)]
        v1 = sum(b << i for i, b in enumerate(bits1)) ^ 0x5412
        v2 = sum(b << i for i, b in enumerate(bits2)) ^ 0x5412
        self.assertEqual(v1, v2)
        self.assertEqual(v1 >> 13, 0)                                          # M = 00
        self.assertEqual(Q._bch(v1 >> 10, 0x537, 10), v1)

    def test_capacity_and_png(self):
        self.assertEqual(Q.matrix("x" * 14)[0], 1)
        self.assertEqual(Q.matrix("x" * 15)[0], 2)
        self.assertEqual(Q.matrix("x" * 213)[0], 10)
        with self.assertRaises(ValueError):
            Q.matrix("x" * 214)
        url = Q.data_url(self.URL)
        self.assertTrue(url.startswith("data:image/png;base64,"))
        raw = base64.b64decode(url.split(",", 1)[1])
        self.assertEqual(raw[:8], b"\x89PNG\r\n\x1a\n")
        self.assertLess(len(url), 20 * 1024)

    def test_against_third_party(self):
        """测试机上装了 qrcode（纯 Python 实现）/ opencv 才跑：逐模块一致、能解码回原文。不是运行依赖。"""
        try:
            import qrcode as ref
        except ImportError:
            ref = None
        try:
            import cv2
            import numpy as np
        except ImportError:
            cv2 = None
        if ref is None and cv2 is None:
            self.skipTest("没装 qrcode / opencv")
        rnd = random.Random(3)
        for n in (1, 14, 15, 40, 72, 84, 85, 106, 122, 123, 152, 180, 181, 213):
            text = "".join(rnd.choice("abcXYZ0189:/?=&-") for _ in range(n))
            if ref is not None:
                for k in range(8):
                    ver, m = Q.matrix(text, mask=k)
                    q = ref.QRCode(error_correction=ref.constants.ERROR_CORRECT_M, mask_pattern=k, border=0)
                    q.add_data(ref.util.QRData(text.encode(), mode=ref.util.MODE_8BIT_BYTE))   # 强制字节模式（不让它挑数字/字母模式）
                    q.make(fit=True)
                    self.assertEqual((q.version, q.get_matrix()), (ver, m), (n, k))
            if cv2 is not None:
                # OpenCV 的定位器对个别大版本偶尔认不出（模块已和参考实现逐个一致），换几个缩放有一个解出来即可
                got = [cv2.QRCodeDetector().detectAndDecode(
                    cv2.imdecode(np.frombuffer(Q.png(text, scale=sc), np.uint8), cv2.IMREAD_GRAYSCALE))[0] for sc in (6, 4, 8)]
                self.assertIn(text, got, n)


if __name__ == "__main__":
    unittest.main()
