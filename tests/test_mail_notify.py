import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 邮箱新邮件推到手机（2026-12-05，重点是验证码）：每账号通知方式、去重、合并、10 分钟窗口、首次回填不推、「邮件」开关、
# cloud-mail 秒级同步（默认 15 秒、旧账号兼容、快速调度不重复并发、退避、每轮 1 个请求）、读信页 otp、隐私。
# 复用 test_mail_pack 的夹具（假 IMAP、假 cloud-mail、临时运行目录）；webpush.send 打桩。
# 用法：python3 -m unittest -v tests.test_mail_notify
import tests.test_mail_pack as T   # noqa: F401  先设 WB_STATE_DIR 再导入 app
import contextlib
import io
import json
import os
import stat
import threading
import time
import unittest
from unittest.mock import patch

from tests.test_mail_pack import Base, CM, cm_mail, make_mail, put_mail
from packs.mail import notify, otp, pack as mail_pack, store, sync
from packs.mail.sources import SourceError, SyncCtx, make
from packs.mail.sources import cloudmail as cm_src
from packs.mail.sources import imap as imap_src
from wbcore import webpush

CODE_TEXT = "您好，您的验证码为 %s，10 分钟内有效，请勿泄露。"


def code_mail(eid, subject, code, ago=30, **kw):
    e = cm_mail(eid, subject, ago=ago, **kw)
    e["text"] = CODE_TEXT % code
    e["content"] = "<p>" + CODE_TEXT % code + "</p>"
    return e


class NotifyBase(Base):
    def setUp(self):
        Base.setUp(self)
        self.pushes = []
        self.p_send = patch.object(webpush, "send", side_effect=lambda *a, **k: self.pushes.append(a) or [])
        self.p_send.start()
        self.p_subs = patch.object(webpush, "has_subs", return_value=True)
        self.p_subs.start()
        self.p_async = patch.object(notify, "ASYNC", False)
        self.p_async.start()
        webpush.set_prefs({"notify": True, "agent": True, "mail": True})
        try:
            os.remove(os.path.join(store.root(), "notified.json"))
        except FileNotFoundError:
            pass

    def tearDown(self):
        self.p_send.stop()
        self.p_subs.stop()
        self.p_async.stop()
        Base.tearDown(self)

    def add_cm(self, **kw):
        CM["users"].setdefault("me@cm.example", {"pw": "cm-pass-1"})
        st, r = self.js("POST", "/api/mail/account/save", dict({"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                               "password": "cm-pass-1", "name": "云邮箱", "cm_all": False}, **kw))
        self.assertEqual(st, 200, r)
        return r["account"]

    def ready_cm(self, **kw):
        """建账号 + 首次回填（一封旧信），之后来的才算新邮件。"""
        cm_mail(1, "老邮件", ago=3600)
        a = self.add_cm(**kw)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [], "首次回填不推")
        return a


class ModeTest(NotifyBase):
    def test_default_code_mode_pushes_only_codes(self):
        a = self.ready_cm()
        self.assertEqual(a["notify"], "code", "新账号默认只推验证码")
        self.assertEqual(store.account(a["id"])["notify"], "code")
        code_mail(2, "【云服务】登录验证", code="482913")
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(len(self.pushes), 1)
        title, body, url, tag, urgency = self.pushes[0]
        mid = store.msg_id(a["id"], "2")
        self.assertEqual(title, "验证码 482913 · 合作方")
        self.assertEqual(body, "【云服务】登录验证")
        self.assertEqual(url, "/?mode=mail&id=" + mid, "点通知直达那封邮件（沿用现有 ?id= 深链）")
        self.assertEqual(tag, "mail-" + a["id"])
        self.assertEqual(urgency, "high")
        # 普通邮件：code 模式不推
        cm_mail(3, "周报", ago=20)
        self.assertEqual(self.sync_ok(a["id"]), 1)
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(len(self.emitted), 2, "事件照常发")

    def test_all_mode_merges_one_push_and_code_first(self):
        a = self.ready_cm(notify="all")
        self.assertEqual(a["notify"], "all")
        code_mail(2, "验证码邮件（旧）", code="111222", ago=50)
        cm_mail(3, "普通 A", ago=40)
        code_mail(4, "验证码邮件（新）", code="333444", ago=30)
        cm_mail(5, "普通 B（最新）", ago=10)
        self.assertEqual(self.sync_ok(a["id"]), 4)
        self.assertEqual(len(self.pushes), 1, "同一轮合并成一条")
        title, body, url, tag, urgency = self.pushes[0]
        self.assertEqual(title, "验证码 333444 · 合作方", "验证码优先，显示最新那封的码")
        self.assertEqual(body, "（4 封新邮件）验证码邮件（新）")
        self.assertEqual(url, "/?mode=mail&id=" + store.msg_id(a["id"], "4"))
        self.assertEqual(urgency, "high")
        # 只有普通邮件：「新邮件 · 发件人」，链到最新那封
        cm_mail(6, "普通 C", ago=20)
        cm_mail(7, "普通 D（最新）", ago=5)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes[1], ("新邮件 · 合作方", "（2 封新邮件）普通 D（最新）",
                                          "/?mode=mail&id=" + store.msg_id(a["id"], "7"), "mail-" + a["id"], "normal"))
        cm_mail(8, "", ago=5)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes[2][:2], ("新邮件 · 合作方", "（无主题）"))

    def test_code_mode_merges_multiple_codes(self):
        a = self.ready_cm()
        code_mail(2, "旧码", code="111222", ago=50)
        cm_mail(3, "广告", ago=40)
        code_mail(4, "新码", code="555666", ago=30)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [("验证码 555666 · 合作方", "（2 封新邮件）新码", "/?mode=mail&id=" + store.msg_id(a["id"], "4"),
                                        "mail-" + a["id"], "high")])

    def test_off_mode_and_validation(self):
        a = self.ready_cm(notify="off")
        code_mail(2, "验证", code="482913")
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [])
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "notify": "loud"})
        self.assertEqual(st, 400)
        self.assertIn("通知方式", r["msg"])
        self.assertEqual(store.account(a["id"])["notify"], "off", "400 什么都不写")
        # 不带 notify 字段（启用 / 停用开关的旧页面）= 沿用
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "name": "改名"})
        self.assertEqual(st, 200, r)
        self.assertEqual(store.account(a["id"])["notify"], "off")
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "notify": "code"})
        self.assertEqual(r["account"]["notify"], "code")
        st, r = self.js("GET", "/api/mail/accounts")
        self.assertEqual(r["notify_modes"], ["off", "code", "all"])
        self.assertEqual(r["fast_choices"], [15, 30, 60])

    def test_old_account_without_fields_is_code_and_15s(self):
        a = self.ready_cm()
        old = dict(store.account(a["id"]))
        old.pop("notify")
        old.pop("fast")
        store.put_account(old)
        pub = next(x for x in self.list_items()["accounts"] if x["id"] == a["id"])
        self.assertEqual((pub["notify"], pub["fast"], pub["interval_s"]), ("code", 15, 15))
        self.assertNotIn("notify", store.account(a["id"]), "旧账号不写盘")
        code_mail(2, "验证", code="904812")
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes[0][0], "验证码 904812 · 合作方")
        # 旧 IMAP 账号：notify = code，没有秒级档
        box = self.gmail_box("boss@gmail.com")
        g = self.add_gmail("boss@gmail.com")
        og = dict(store.account(g["id"]))
        og.pop("notify")
        store.put_account(og)
        pub = next(x for x in self.list_items()["accounts"] if x["id"] == g["id"])
        self.assertEqual(pub["notify"], "code")
        self.assertNotIn("fast", pub)
        self.assertEqual(pub["interval_s"], 300)
        self.assertEqual(sync.fast_s(store.account(g["id"])), 0)
        del box


class GateTest(NotifyBase):
    def test_ten_minute_window(self):
        a = self.ready_cm()
        code_mail(2, "太旧了", code="111111", ago=700)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [], "收信时间超过 10 分钟不推")
        code_mail(3, "未来时间", code="222333", ago=-1500)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [], "比现在晚 10 分钟以上的也不认")
        code_mail(4, "刚到", code="444555", ago=590)
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes[0][0], "验证码 444555 · 合作方")

    def test_dedupe_persisted_locked_atomic(self):
        a = self.ready_cm()
        code_mail(2, "验证", code="482913")
        self.sync_ok(a["id"])
        mid = store.msg_id(a["id"], "2")
        self.assertEqual(len(self.pushes), 1)
        self.assertIsNone(notify.handle(a["id"], [mid]), "同一封只推一次")
        self.assertEqual(len(self.pushes), 1)
        self.assertTrue(notify.seen(mid))
        p = os.path.join(store.root(), "notified.json")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        self.assertIn(mid, d)
        self.assertNotIn("482913", json.dumps(d), "去重文件里只有邮件 id 和时间")
        # 只留近期：过期的清掉；数量有上限
        now = int(time.time())
        with open(p, "w", encoding="utf-8") as f:
            json.dump(dict(d, mOLD=now - notify.KEEP - 10), f)
        with patch.object(notify, "KEEP_MAX", 2):
            notify.claim(["mX1", "mX2", "mX3"], now + 5)
        with open(p, encoding="utf-8") as f:
            d2 = json.load(f)
        self.assertNotIn("mOLD", d2)
        self.assertEqual(len(d2), 2)
        # 坏文件当空，不报错
        with open(p, "w") as f:
            f.write("{bad")
        self.assertEqual(notify.claim(["mY"]), ["mY"])
        self.assertEqual([x for x in os.listdir(store.root()) if x.startswith("notified.json.")], [], "原子写不留临时文件")

    def test_concurrent_claim_only_once(self):
        got = []
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            got.extend(notify.claim(["mSame"]))
        ts = [threading.Thread(target=worker) for _ in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(got, ["mSame"])

    def test_initial_backfill_never_pushes(self):
        code_mail(1, "回填里的验证码", code="123987", ago=10)
        a = self.add_cm()
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [])
        self.assertFalse(notify.seen(store.msg_id(a["id"], "1")))
        notify.on_new(a["id"], [store.msg_id(a["id"], "1")], True)
        self.assertEqual(self.pushes, [])

    def test_mail_pref_off_and_no_devices(self):
        a = self.ready_cm()
        webpush.set_prefs({"mail": False})
        code_mail(2, "验证", code="482913")
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes, [], "系统设置「邮件」关了不推")
        webpush.set_prefs({"mail": True, "notify": False, "agent": False})
        code_mail(3, "验证 2", code="582913")
        self.sync_ok(a["id"])
        self.assertEqual(self.pushes[0][0], "验证码 582913 · 合作方", "「工作台提醒」总开关不管邮件（现有语义不变）")
        self.p_subs.stop()
        with patch.object(webpush, "has_subs", return_value=False):
            code_mail(4, "验证 3", code="682913")
            self.sync_ok(a["id"])
        self.p_subs.start()
        self.assertEqual(len(self.pushes), 1, "没有设备订阅不推")

    def test_async_path_and_errors_do_not_leak(self):
        a = self.ready_cm()
        code_mail(2, "验证", code="482913")
        self.p_async.stop()
        done = threading.Event()
        self.p_send.stop()
        out = io.StringIO()
        with patch.object(webpush, "send", side_effect=lambda *x, **k: (done.set(), (_ for _ in ()).throw(RuntimeError("boom 482913")))):
            with contextlib.redirect_stdout(out):
                self.sync_ok(a["id"])
                self.assertTrue(done.wait(5), "后台线程里发推送")
                time.sleep(0.2)
        self.p_send.start()
        self.p_async.start()
        self.assertIn("新邮件推送出错（RuntimeError）", out.getvalue())
        self.assertNotIn("482913", out.getvalue(), "日志不带验证码")


class ImapBodyTest(NotifyBase):
    def test_lazy_bodies_fetched_max_five_and_failures_skip(self):
        box = self.gmail_box("boss@gmail.com")
        put_mail(box, make_mail("老信"), idate=time.time() - 7200)
        g = self.add_gmail("boss@gmail.com")
        self.sync_ok(g["id"])
        # 7 封大邮件（同步时只拉信头），码只在正文里
        for i in range(7):
            put_mail(box, make_mail("登录提醒 %d" % i, body="您的验证码是 %06d，请勿泄露。" % (300000 + i),
                                    date=time.time() - 60 + i), idate=time.time() - 60 + i)
        with patch.object(imap_src, "BODY_SYNC_MAX", 10):
            self.assertEqual(self.sync_ok(g["id"]), 7)
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0][0], "验证码 300006 · 张三", "新的在前，最新那封的码")
        self.assertTrue(self.pushes[0][1].startswith("（5 封新邮件）"), "每轮最多取 5 封正文")
        lazy = [m for m in store.q("SELECT body_state FROM msgs WHERE account=?", (g["id"],)) if m["body_state"] == "lazy"]
        self.assertEqual(len(lazy), 2)
        # 取正文失败：当没有码（code 模式不推）
        put_mail(box, make_mail("登录提醒 X", body="您的验证码是 777888"), idate=time.time())
        with patch.object(imap_src, "BODY_SYNC_MAX", 10), \
                patch.object(imap_src.ImapSource, "fetch_body", side_effect=SourceError("network", "断了")):
            self.sync_ok(g["id"])
        self.assertEqual(len(self.pushes), 1)
        # 小邮件同步时就有正文：直接识别
        put_mail(box, make_mail("Sign in", body="Your verification code is 246810."), idate=time.time())
        self.sync_ok(g["id"])
        self.assertEqual(self.pushes[1][:2], ("验证码 246810 · 张三", "Sign in"))


class FastSyncTest(NotifyBase):
    def test_cloudmail_default_15s_choices_and_imap_rejects(self):
        a = self.ready_cm()
        self.assertEqual((a["fast"], a["interval_s"]), (15, 15), "cloud-mail 默认 15 秒")
        self.assertEqual(store.account(a["id"])["fast"], 15)
        st = store.get_state(a["id"])["_sync"]
        self.assertLessEqual(st["next_at"] - int(time.time()), 16)
        base = {"id": a["id"], "kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example"}
        for bad in (7, 45, True, "abc", [15]):
            st_, r = self.js("POST", "/api/mail/account/save", dict(base, fast=bad))
            self.assertEqual(st_, 400, bad)
        st_, r = self.js("POST", "/api/mail/account/save", dict(base, fast="30"))
        self.assertEqual(r["account"]["fast"], 30)
        st_, r = self.js("POST", "/api/mail/account/save", dict(base, fast=0, interval=10))
        self.assertEqual((r["account"]["fast"], r["account"]["interval_s"]), (0, 600), "0 = 用分钟档")
        st_, r = self.js("POST", "/api/mail/account/save", dict(base, name="不带 fast"))
        self.assertEqual(r["account"]["fast"], 0, "不带字段 = 沿用")
        # 改短间隔：下一次同步不晚于现在 + 新间隔
        s = store.get_state(a["id"])
        s["_sync"]["next_at"] = int(time.time()) + 3000
        store.put_state(a["id"], s)
        self.js("POST", "/api/mail/account/save", dict(base, fast=15))
        self.assertLessEqual(store.get_state(a["id"])["_sync"]["next_at"] - int(time.time()), 15)
        # IMAP 没有秒级档
        self.gmail_box("boss@gmail.com")
        st_, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "gmail", "user": "boss@gmail.com",
                                                            "password": "abcd efgh ijkl mnop", "fast": 15})
        self.assertEqual(st_, 400)
        self.assertIn("没有秒级同步", r["msg"])
        g = self.add_gmail("boss@gmail.com", fast=0)
        self.assertNotIn("fast", store.account(g["id"]))
        self.assertEqual(g["interval_s"], 300)

    def test_backoff_uses_seconds(self):
        a = self.ready_cm()
        acct = store.account(a["id"])
        self.assertEqual(sync._backoff(acct, 1, "network"), 15)
        self.assertEqual(sync._backoff(acct, 2, "timeout"), 30)
        self.assertEqual(sync._backoff(acct, 30, "network"), sync.BACKOFF_MAX)
        self.assertEqual(sync._backoff(acct, 1, "auth"), sync.AUTH_MIN_BACKOFF, "认证失败的最小退避不变")
        self.assertEqual(sync._backoff(dict(acct, fast=0, interval=5), 1, "network"), 300)
        # 真失败一次：下一次在 15 秒后
        CM["users"]["me@cm.example"]["pw"] = "changed"
        cm_src.forget_token(a["id"])
        ok, msg, n = sync.run_now(a["id"])
        self.assertFalse(ok)
        self.assertGreaterEqual(store.get_state(a["id"])["_sync"]["next_at"] - int(time.time()), sync.AUTH_MIN_BACKOFF - 5)

    def test_fast_tick_kicks_only_due_fast_accounts_and_needs_heartbeat(self):
        a = self.ready_cm()
        self.gmail_box("boss@gmail.com")
        g = self.add_gmail("boss@gmail.com")
        for aid in (a["id"], g["id"]):
            s = store.get_state(aid)
            s["_sync"] = dict(s.get("_sync") or {}, next_at=0)
            store.put_state(aid, s)
        self.kick.stop()
        try:
            started = []
            with patch.object(sync, "_run", side_effect=lambda aid, forced, inline=False: started.append((aid, forced))):
                sync._fast["beat"] = 0
                self.assertEqual(sync.fast_tick(), [], "没有心跳（包停用了）什么也不做")
                sync._fast["beat"] = time.time()
                self.assertEqual(sync.fast_tick(), [a["id"]], "只踢秒级账号，IMAP 不管")
                time.sleep(0.2)
            self.assertEqual(started, [(a["id"], False)], "快速调度是后台定时同步（不是 forced）")
        finally:
            sync._fast["beat"] = 0
            with sync._lock:
                sync._running.clear()
            self.kick.start()

    def test_no_concurrent_sync_of_same_account(self):
        a = self.ready_cm()
        s = store.get_state(a["id"])
        s["_sync"]["next_at"] = 0
        store.put_state(a["id"], s)
        gate, calls = threading.Event(), []

        def slow(aid, forced):
            calls.append(aid)
            gate.wait(5)
            return True, "", 0
        self.kick.stop()
        try:
            with patch.object(sync, "_sync_one", side_effect=slow):
                sync._fast["beat"] = time.time()
                first = sync.fast_tick()
                time.sleep(0.2)
                again = [sync.fast_tick() for _ in range(3)] + [sync.kick(), sync.kick(force=[a["id"]])]
                ok, msg, n = sync.run_now(a["id"])
                gate.set()
                time.sleep(0.3)
            self.assertEqual(first, [a["id"]])
            self.assertEqual(again, [[], [], [], [], []])
            self.assertFalse(ok)
            self.assertIn("正在同步", msg)
            self.assertEqual(calls, [a["id"]], "同一账号同时只有一个同步")
        finally:
            sync._fast["beat"] = 0
            self.kick.start()

    def test_refresh_starts_one_fast_thread(self):
        with patch.object(sync, "keepalive", return_value=[]):
            sync.refresh()
            t1 = sync._fast["thread"]
            sync.refresh()
            self.assertIs(sync._fast["thread"], t1)
        self.assertTrue(t1.is_alive())
        self.assertEqual(t1.name, "mail-fast-sync")
        self.assertLess(time.time() - sync._fast["beat"], 5)
        sync._fast["beat"] = 0   # 心跳断了：后台线程什么也不做（不干扰别的用例）

    def test_quick_sync_one_request(self):
        a = self.ready_cm()
        CM["calls"][:] = []
        logins = CM["logins"]
        cm_mail(2, "新信", ago=5)
        ok, msg, n = sync._sync_one(a["id"], False)
        self.assertTrue(ok, msg)
        self.assertEqual(n, 1)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/latest"],
                         "后台定时同步：令牌、地址列表都用缓存，只 1 个增量请求（2026-12-08）")
        self.assertEqual(CM["calls"][0][1]["emailId"], "1", "游标 = 见过的最大 emailId")
        self.assertEqual(CM["logins"], logins)
        CM["calls"][:] = []
        ok, msg, n = sync._sync_one(a["id"], False)
        self.assertEqual((ok, n), (True, 0))
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/latest"])
        self.assertEqual(CM["calls"][0][1]["emailId"], "2")
        CM["calls"][:] = []
        sync._sync_one(a["id"], True)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/account/list", "/api/email/list"], "立即同步不用地址缓存、走完整翻页")
        # 「所有地址」被拒降级后，30 分钟内快速同步不再先试 allEmail（按 user 走增量）
        st, r = self.js("POST", "/api/mail/account/save", {"id": a["id"], "kind": "cloudmail", "base": self.cm_base,
                                                          "user": "me@cm.example", "cm_all": True})
        self.assertEqual(st, 200, r)
        sync._sync_one(a["id"], True)
        self.assertEqual(store.get_state(a["id"])["cm_mode"], "user")
        CM["calls"][:] = []
        ok, msg, n = sync._sync_one(a["id"], False)
        self.assertTrue(ok, msg)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/latest"])
        self.assertEqual(CM["calls"][0][1]["allReceive"], "1")
        self.assertIn("权限", store.get_state(a["id"])["cm_note"], "降级提示保留")
        # 到点了再试一次 allEmail（走完整翻页）
        s = store.get_state(a["id"])
        s["cm_all_try"] = int(time.time()) - cm_src.ALL_RETRY - 5
        store.put_state(a["id"], s)
        CM["calls"][:] = []
        sync._sync_one(a["id"], False)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/allEmail/list", "/api/email/list"])
        # 管理员：all 模式也是 1 个增量请求
        CM["users"]["me@cm.example"]["admin"] = True
        sync._sync_one(a["id"], True)
        CM["calls"][:] = []
        sync._sync_one(a["id"], False)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/allEmail/latest"])

    def test_quick_latest_unread_and_fallbacks(self):
        a = self.ready_cm()
        aid = a["id"]
        # 到点：增量之外另取一页摘要（full=0）同步已读状态
        CM["emails"][0]["unread"] = 1
        s = store.get_state(aid)
        s["cm_unread_at"] = int(time.time()) - cm_src.UNREAD_TTL - 5
        store.put_state(aid, s)
        CM["calls"][:] = []
        self.assertTrue(sync._sync_one(aid, False)[0])
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/latest", "/api/email/list"])
        self.assertEqual(CM["calls"][1][1]["full"], "0", "已读同步只要摘要，不要全文")
        rows = self.js("GET", "/api/mail/list?account=" + aid)[1]
        items = rows.get("items") or rows.get("list") or []
        if items:
            self.assertFalse(items[0].get("unread"), "cloud-mail 上标了已读，工作台跟着变")
        CM["calls"][:] = []
        sync._sync_one(aid, False)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/latest"], "10 分钟内不再取摘要")
        # 新信满 50 封：退回完整翻页，一封不漏
        for i in range(60):
            cm_mail(100 + i, "批量 %d" % i, ago=5)
        CM["calls"][:] = []
        ok, msg, n = sync._sync_one(aid, False)
        self.assertTrue(ok, msg)
        self.assertEqual(n, 60)
        self.assertEqual([c[0] for c in CM["calls"]][:2], ["/api/email/latest", "/api/email/list"])
        # 老版本没有增量接口（404）：退回翻页，一天内不再试
        CM["no_latest"] = True
        cm_mail(200, "老版本新信", ago=5)
        CM["calls"][:] = []
        ok, msg, n = sync._sync_one(aid, False)
        self.assertEqual((ok, n), (True, 1), msg)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/latest", "/api/email/list"])
        self.assertGreater(store.get_state(aid).get("cm_nolatest") or 0, 0)
        CM["calls"][:] = []
        sync._sync_one(aid, False)
        self.assertEqual([c[0] for c in CM["calls"]], ["/api/email/list"])

    def test_syncctx_quick_default_false(self):
        self.assertFalse(SyncCtx().quick)
        self.assertTrue(SyncCtx(quick=True).quick)


class ReaderPrivacyTest(NotifyBase):
    def test_reader_otp_field_and_privacy(self):
        a = self.ready_cm(notify="all")
        code_mail(2, "登录验证", code="482913")
        cm_mail(3, "普通", ago=5)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.sync_ok(a["id"])
        self.assertNotIn("482913", out.getvalue(), "服务器日志不带验证码")
        m2, m3 = store.msg_id(a["id"], "2"), store.msg_id(a["id"], "3")
        st, r = self.js("GET", "/api/mail/get?id=" + m2)
        self.assertEqual(r["msg"]["otp"], "482913")
        st, r = self.js("GET", "/api/mail/get?id=" + m3)
        self.assertEqual(r["msg"]["otp"], "")
        # 事件 payload 没有验证码字段
        for args, kw in self.emitted:
            payload = args[2]
            self.assertNotIn("otp", payload)
            self.assertNotIn("code", payload)
        # Agent 的 mail.get 不加 otp 字段（正文本来就在 text 里，由读邮件闸门管）
        class Ctx:
            agent, caller = "", "pack:test"
        res = mail_pack.cap_get({"id": m2}, Ctx())
        self.assertNotIn("otp", res["mail"])
        # 列表、首页卡片、全局搜索不带
        self.assertNotIn("482913", json.dumps(self.list_items(), ensure_ascii=False).replace(CODE_TEXT % "482913", ""))
        self.assertNotIn("otp", json.dumps(mail_pack.home_card(), ensure_ascii=False))
        # 审计日志、去重文件没有验证码
        for fn in ("access.log", "notified.json"):
            p = os.path.join(store.root(), fn)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    self.assertNotIn("482913", f.read(), fn)

    def test_static_and_settings_card(self):
        from packs.mail import views
        from wbcore import views_pages
        self.assertEqual(views.ASSET_VER, "20261205mn1")
        with open(os.path.join(str(REPO_ROOT), "packs", "mail", "static", "mail.js"), encoding="utf-8") as f:
            js = f.read()
        for k in ("wbmOtpCopy", "navigator.clipboard", "execCommand(\"copy\")", "已复制", "wbmFNotify", "fast_choices", "s15"):
            self.assertIn(k, js)
        self.assertNotIn("=>", js, "ES5")
        self.assertNotIn("`", js)
        with open(os.path.join(str(REPO_ROOT), "packs", "mail", "static", "mail.css"), encoding="utf-8") as f:
            self.assertIn(".wbm-otp", f.read())
        self.assertIn('data-pp="mail"', views_pages.PUSH_JS if hasattr(views_pages, "PUSH_JS") else open(views_pages.__file__, encoding="utf-8").read())
        # 「邮件」开关走现有 /api/push/prefs（登录 + X-WB）
        st, r = self.js("POST", "/api/push/prefs", {"mail": False})
        self.assertEqual(st, 200, r)
        self.assertFalse(r["prefs"]["mail"])
        self.assertEqual(self.js("POST", "/api/push/prefs", {"mail": True}, xwb=False)[0], 403)
        self.assertEqual(self.js("POST", "/api/push/prefs", {"mail": True}, auth=False)[0], 401)
        webpush.set_prefs({"mail": True})


if __name__ == "__main__":
    unittest.main()
