"""系统通知（Web Push）：加密向量、订阅存储、发送与作废清理、聊天监视、接口与设置页。

用法：python3 tests/test_webpush.py（只用标准库；装了 cryptography 时多做一次交叉解密核对）
"""
import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
import atexit as _atexit
import os as _os
import shutil as _shutil
import tempfile as _tempfile
_WB_TEST_STATE = _tempfile.mkdtemp(prefix="wb-test-state-")
_os.environ["WB_STATE_DIR"] = _WB_TEST_STATE
_atexit.register(_shutil.rmtree, _WB_TEST_STATE, True)

import json
import os
import shutil
import time
import unittest

import app  # noqa: F401
from wbcore import webpush as w
from wbcore import chat as ch

UA_PUB = w.b64u_dec("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")
AUTH = w.b64u_dec("BTBZMqHH6r4Tts7J_aSIgg")


def fake_sub(n=1):
    return {"endpoint": "https://push.example.net/push/abc%d" % n,
            "keys": {"p256dh": w.b64u(UA_PUB), "auth": w.b64u(AUTH)}}


class CryptoTest(unittest.TestCase):
    def test_rfc8291_example(self):
        exp = w.b64u_dec("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
        d = int.from_bytes(w.b64u_dec("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
        out = w.encrypt_payload(b"When I grow up, I want to be a watermelon", UA_PUB, AUTH,
                                as_key=(d, w._mul(d, (w._GX, w._GY))), salt=exp[:16])
        self.assertEqual(out, exp)

    def test_gcm_nist_case3_and_4(self):
        k = bytes.fromhex("feffe9928665731c6d6a8f9467308308")
        iv = bytes.fromhex("cafebabefacedbaddecaf888")
        p = bytes.fromhex("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b391aafd255")
        c = "42831ec2217774244b7221b784d0d49ce3aa212f2c02a4e035c17e2329aca12e21d514b25466931c7d8f6a5aac84aa051ba30b396a0aac973d58e091473f5985"
        self.assertEqual(w.aes128gcm_encrypt(k, iv, p).hex(), c + "4d5c2af327cd64a62cf35abd2ba6fab4")
        aad = bytes.fromhex("feedfacedeadbeeffeedfacedeadbeefabaddad2")
        self.assertEqual(w.aes128gcm_encrypt(k, iv, p[:60], aad).hex(), c[:120] + "5bc94fbc3221a5db94fae95ae7121a47")
        self.assertEqual(w.aes128gcm_encrypt(b"\0" * 16, b"\0" * 12, b"").hex(), "58e2fccefa7e3061367f1d57a4e7455a")

    def test_es256_sign_verify(self):
        d, pt = w.gen_key()
        sig = w.es256_sign(d, b"hello")
        self.assertEqual(len(sig), 64)
        self.assertTrue(w.es256_verify(pt, b"hello", sig))
        self.assertFalse(w.es256_verify(pt, b"hellx", sig))
        self.assertFalse(w.es256_verify(pt, b"hello", b"\0" * 64))
        try:
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives import hashes
            from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        except ImportError:
            return
        pk = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), w._pub_bytes(pt))
        pk.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                  b"hello", ec.ECDSA(hashes.SHA256()))

    def test_cross_decrypt_if_cryptography(self):
        try:
            import hashlib
            import hmac
            from cryptography.hazmat.primitives.asymmetric import ec
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            self.skipTest("没装 cryptography")
        priv = ec.generate_private_key(ec.SECP256R1())
        ua = priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        a = os.urandom(16)
        msg = ("中文、emoji 🏭 " * 60).encode()
        body = w.encrypt_payload(msg, ua, a)
        salt, aspub, ct = body[:16], body[21:86], body[86:]
        self.assertEqual(int.from_bytes(body[16:20], "big"), 4096)
        sec = priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), aspub))

        def h(s, i, info, n):
            return hmac.new(hmac.new(s, i, hashlib.sha256).digest(), info + b"\x01", hashlib.sha256).digest()[:n]
        ikm = h(a, sec, b"WebPush: info\x00" + ua + aspub, 32)
        pt = AESGCM(h(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)).decrypt(h(salt, ikm, b"Content-Encoding: nonce\x00", 12), ct, None)
        self.assertEqual(pt, msg + b"\x02")

    def test_bad_keys_rejected(self):
        with self.assertRaises(ValueError):
            w.encrypt_payload(b"x", b"\x04" + b"\x01" * 64, AUTH)        # 不在曲线上
        with self.assertRaises(ValueError):
            w.encrypt_payload(b"x", UA_PUB, b"short")
        with self.assertRaises(ValueError):
            w.encrypt_payload(b"x" * 5000, UA_PUB, AUTH)


class StoreTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(w._dir(), ignore_errors=True)
        self.calls = []
        w.SENDER = self.sender
        self.codes = {}

    def tearDown(self):
        w.SENDER = None

    def sender(self, sub, body, urgency, topic):
        self.calls.append((sub["endpoint"], len(body), urgency, topic))
        return self.codes.get(sub["endpoint"], (201, ""))

    def test_vapid_persist_private_and_regenerates_when_broken(self):
        k1 = w.public_key()
        self.assertEqual(k1, w.public_key())
        f = os.path.join(w._dir(), "push_vapid.json")
        self.assertEqual(os.stat(f).st_mode & 0o777, 0o600)
        with open(f, "w") as fh:
            fh.write("{bad")
        k2 = w.public_key()
        self.assertNotEqual(k1, k2)
        hdr = w._vapid_header("https://fcm.googleapis.com/fcm/send/x")
        self.assertTrue(hdr.startswith("vapid t=") and (", k=" + k2) in hdr)
        tok = hdr[8:].split(",")[0]
        h, c, s = tok.split(".")
        claim = json.loads(w.b64u_dec(c))
        self.assertEqual(claim["aud"], "https://fcm.googleapis.com")
        self.assertTrue(claim["sub"].startswith(("mailto:", "https://")))
        self.assertTrue(w.es256_verify(w._parse_pub(w.b64u_dec(k2)), (h + "." + c).encode(), w.b64u_dec(s)))

    def test_subscribe_validation_dedupe_and_cap(self):
        for bad in (None, {}, {"endpoint": "http://x/y", "keys": fake_sub()["keys"]},
                    {"endpoint": "https://x/y", "keys": {"p256dh": "AAAA", "auth": w.b64u(AUTH)}},
                    {"endpoint": "https://x/y", "keys": {"p256dh": w.b64u(UA_PUB), "auth": "AA"}}):
            with self.assertRaises(ValueError):
                w.subscribe({"subscription": bad})
        a = w.subscribe({"subscription": fake_sub(1), "label": "iPhone"})
        b = w.subscribe({"subscription": fake_sub(1), "label": ""})
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(b["label"], "iPhone")
        c = w.subscribe({"subscription": fake_sub(2), "old_endpoint": fake_sub(1)["endpoint"], "label": "x"})
        self.assertEqual(c["id"], a["id"])                       # 换了 endpoint（pushsubscriptionchange）沿用同一条
        self.assertEqual(len(w.status()["subs"]), 1)
        for i in range(30):
            w.subscribe({"subscription": fake_sub(100 + i), "label": "d%d" % i})
        self.assertEqual(len(w.status()["subs"]), w.MAX_SUBS)
        st = w.status()
        self.assertNotIn("endpoint", json.dumps(st))             # 前端拿不到 endpoint 和密钥
        self.assertNotIn(w.b64u(AUTH), json.dumps(st))
        self.assertEqual(w.unsubscribe({"id": st["subs"][0]["id"]}), 1)
        self.assertEqual(w.unsubscribe({"id": "nope"}), 0)

    def test_send_results_and_dead_cleanup(self):
        w.subscribe({"subscription": fake_sub(1), "label": "A"})
        w.subscribe({"subscription": fake_sub(2), "label": "B"})
        w.subscribe({"subscription": fake_sub(3), "label": "C"})
        self.codes[fake_sub(2)["endpoint"]] = (410, "gone")
        self.codes[fake_sub(3)["endpoint"]] = (0, "timeout")
        res = w.send("标题", "正文" * 2000, "/?mode=agent&a=muse", "c-muse", "high")
        self.assertEqual([r["ok"] for r in res], [True, False, False])
        self.assertTrue(res[1]["removed"])
        self.assertTrue(all(c[1] < 4096 for c in self.calls))     # 长正文被截短，加密后不超过一条记录
        self.assertEqual(self.calls[0][2:], ("high", "c-muse"))
        subs = {s["label"]: s for s in w.status()["subs"]}
        self.assertEqual(sorted(subs), ["A", "C"])
        self.assertTrue(subs["A"]["last_ok"])
        self.assertIn("timeout", subs["C"]["last_err"])
        self.assertEqual(len(w.send("t", only=subs["A"]["id"])), 1)
        self.assertEqual(w.send("t", url="https://evil.example/")[0]["ok"], True)   # 外链 url 会被换成 /

    def test_prefs(self):
        self.assertEqual(w.set_prefs({"agent": False, "bogus": True, "notify": "yes"}), {"notify": True, "agent": False, "mail": True})
        self.assertEqual(w.status()["prefs"], {"notify": True, "agent": False, "mail": True})
        # 2026-12-05 只增 mail（邮箱新邮件推送）：默认开、只认布尔、和其他开关互不影响
        self.assertEqual(w.set_prefs({"mail": "no"})["mail"], True)
        self.assertEqual(w.set_prefs({"mail": False}), {"notify": True, "agent": False, "mail": False})
        self.assertEqual(w.prefs(), {"notify": True, "agent": False, "mail": False})


class ScanTest(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(w._dir(), ignore_errors=True)
        shutil.rmtree(ch.CHAT_HISTORY_DIR, ignore_errors=True)
        os.makedirs(ch.CHAT_HISTORY_DIR, exist_ok=True)
        w._mtimes.clear()
        self.pushed = []
        w.SENDER = lambda *a: (201, "")

    def tearDown(self):
        w.SENDER = None

    def push(self, *a):
        self.pushed.append(a)

    def bump(self):
        w._mtimes.clear()

    def test_seed_then_push_only_non_user_recent(self):
        aid = ch.CHAT_AGENTS[0][0]
        ch.chat_append(aid, "user", "old question")
        ch.chat_append(aid, aid, "old answer")
        self.assertEqual(w.scan_once(push=self.push), 0)         # 第一次只记下
        w.subscribe({"subscription": fake_sub(), "label": "A"})
        ch.chat_append(aid, "user", "new question")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)          # 用户自己的不推
        ch.chat_append(aid, aid, "第一段\n第二段")
        ch.chat_append(aid, aid, "再补一句")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 1)
        title, body, url, tag, urg = self.pushed[-1]
        self.assertEqual(title, ch.CHAT_AGENTS[0][1])
        self.assertIn("2 条新消息", body)
        self.assertIn("再补一句", body)
        self.assertEqual(url, "/?mode=agent&a=" + aid)
        self.assertEqual(tag, "c-" + aid)
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)          # 不重复

    def test_notice_title_prefs_and_age(self):
        aid = ch.CHAT_AGENTS[0][0]
        ch.chat_append(aid, aid, "seed")
        w.scan_once(push=self.push)
        w.subscribe({"subscription": fake_sub(), "label": "A"})
        ch.chat_append(aid, "工作台", "🏭 装置动态（1 条新消息）\n• 某装置停车")
        self.bump()
        w.scan_once(push=self.push)
        t, b, _u, _tag, urg = self.pushed[-1]
        self.assertEqual((t, urg), ("🏭 装置动态（1 条新消息）", "high"))
        self.assertIn("某装置停车", b)
        w.set_prefs({"notify": False})
        ch.chat_append(aid, "工作台", "提醒")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)
        w.set_prefs({"notify": True, "agent": False})
        ch.chat_append(aid, aid, "agent 消息")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)
        w.set_prefs({"agent": True})
        ch.chat_append(aid, aid, "很久以前")
        self.bump()
        self.assertEqual(w.scan_once(now=time.time() + 3600, push=self.push), 0)   # 超过 10 分钟的不推

    def test_new_conversation_and_no_subs_and_corrupt(self):
        aid = ch.CHAT_AGENTS[0][0]
        ch.chat_append(aid, aid, "seed")
        w.scan_once(push=self.push)
        ch.chat_append(aid, aid, "没人订阅时")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)          # 没设备：只推进度
        w.subscribe({"subscription": fake_sub(), "label": "A"})
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)          # 订阅前的消息不补发
        with open(os.path.join(ch.CHAT_HISTORY_DIR, "g-abcdef.json"), "w", encoding="utf-8") as f:
            json.dump([{"id": 1, "from": aid, "text": "群里新消息", "ts": int(time.time())}], f)
        with open(os.path.join(ch.CHAT_HISTORY_DIR, "bad.json"), "w") as f:
            f.write("{oops")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 1)          # 新会话也推，坏文件跳过
        self.assertIn("群里新消息", self.pushed[-1][1])
        with open(os.path.join(w._dir(), "push_seen.json"), "w") as f:
            f.write("not json")
        self.bump()
        self.assertEqual(w.scan_once(push=self.push), 0)          # 进度文件坏了：重新只记不推


class ApiTest(unittest.TestCase):
    def test_http_endpoints_and_settings_page(self):
        from tests.test_packs import Server
        s = Server()
        try:
            st, d = s.json("/api/push/status")
            self.assertEqual(st, 200)
            self.assertTrue(d["ok"] and len(w.b64u_dec(d["publicKey"])) == 65)
            self.assertEqual(s.req("POST", "/api/push/subscribe", json.dumps({"subscription": fake_sub()}).encode(),
                                   {"Content-Type": "application/json"})[0], 403)          # 没 X-WB
            st, d = s.json("/api/push/test", {})
            self.assertFalse(d["ok"])
            self.assertIn("还没有设备", d["msg"])
            st, d = s.json("/api/push/subscribe", {"subscription": {"endpoint": "http://x"}})
            self.assertEqual(st, 400)
            sub = {"endpoint": "https://127.0.0.1:9/push/x", "keys": fake_sub()["keys"]}
            st, d = s.json("/api/push/subscribe", {"subscription": sub, "label": "测试机"})
            self.assertEqual(st, 200)
            st, d = s.json("/api/push/test", {"id": d["sub"]["id"]})
            self.assertFalse(d["ok"])
            self.assertEqual(d["results"][0]["status"], 0)
            st, d = s.json("/api/push/prefs", {"agent": False})
            self.assertEqual(d["prefs"]["agent"], False)
            page = s.page("settings")
            self.assertIn('id="pu-card"', page)
            st, _, sw = s.req("GET", "/sw.js")
            self.assertIn("addEventListener('push'", sw)
            self.assertIn("notificationclick", sw)
            # 点通知只认顶层窗口，先发 notify-open 让页面自己换页（2026-12-01，修「页中页」）
            self.assertIn("frameType!=='nested'", sw)
            self.assertIn("notify-open", sw)
            self.assertIn("notify-open", page)
            self.assertIn("pushsubscriptionchange", sw)
            # SW 只接管顶层页面导航：iframe 导航经 SW 转发会丢掉 Sec-Fetch-Dest:iframe，服务端会再套一层播放器
            self.assertIn("e.request.destination!=='document'", sw)
            st, d = s.json("/api/push/unsubscribe", {"endpoint": sub["endpoint"]})
            self.assertEqual(d["removed"], 1)
            ck, s.cookie = s.cookie, ""
            self.assertIn(s.req("GET", "/api/push/status")[0], (302, 401, 403))
            s.cookie = ck
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
