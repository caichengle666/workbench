import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 邮件删除 = 移到邮件服务器的垃圾箱，可撤销（2026-12-03）。复用 test_mail_pack 的夹具（假 IMAP、假 cloud-mail、临时运行目录），
# 假 IMAP 再加多文件夹、LIST（带 / 不带 \Trash）、CAPABILITY（MOVE / UIDPLUS 可配）、MOVE / COPY / STORE / EXPUNGE / UID EXPUNGE、
# SEARCH DELETED / HEADER Message-ID、XOAUTH2；假 cloud-mail 加 DELETE /api/email/delete、/api/allEmail/delete。
import tests.test_mail_pack as T   # noqa: F401  先设 WB_STATE_DIR 再导入 app
import email
import imaplib
import json
import os
import re
import time
import unittest
from unittest.mock import patch

from tests.test_mail_pack import Base, CM, CMHandler, SERVERS, cm_mail, make_mail, new_box, put_mail, sync_playwright, SHOTS
from wbcore import agent_confirm
from wbcore import changes
from wbcore import chat as chat_mod
from wbcore import journal
from wbcore.config import state_path
from wbcore.plugins import capabilities as caps
from wbcore.plugins import handoff as handoff_mod
from packs.mail import oauth, pack as mail_pack, store, sync, trash, views
from packs.mail.sources import imap as imap_src

LOG = []
CN_TRASH = imap_src.utf7_encode("[Gmail]/已删除邮件")   # Gmail 中文界面的垃圾箱名（带 \Trash 特殊用途）


def _msgid(raw):
    v = email.message_from_bytes(raw).get("Message-ID") or ""
    return v.strip()


def folder(uv=50, use=""):
    return {"uv": uv, "next": 1, "msgs": {}, "use": use}


class TrashIMAP(T.FakeIMAP):
    """多文件夹的假 IMAP。账号的 box（= INBOX）上可以配：caps（登录后 CAPABILITY 多报的，如 MOVE / UIDPLUS）、
    folders {名字（已编码）: {uv, next, msgs, use: "\\Trash" 或 ""}}、token（XOAUTH2 认的 access token）。"""

    def login(self, user, pw):
        r = T.FakeIMAP.login(self, user, pw)
        self.inbox = self.box
        return r

    def authenticate(self, mech, cb):
        raw = cb(b"")
        raw = raw.encode() if isinstance(raw, str) else raw
        m = re.fullmatch(rb"user=([^\x01]+)\x01auth=Bearer ([^\x01]+)\x01\x01", raw)
        if mech != "XOAUTH2" or not m:
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] bad")
        user, tok = m.group(1).decode(), m.group(2).decode()
        box = SERVERS.get(self.host, {}).get(user)
        if not box or box.get("token") != tok:
            cb(b'{"status":"401"}')
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Invalid credentials")
        LOG.append(("xoauth2", user))
        box["logins"] += 1
        self.box = self.inbox = box
        return "OK", [b"Success"]

    def capability(self):
        return "OK", [(" ".join(["IMAP4rev1"] + sorted(self.inbox.get("caps", ())))).encode()]

    def list(self, directory='""', pattern="*"):
        LOG.append(("list",))
        out = [b'(\\HasNoChildren) "/" "INBOX"']
        for name, f in self.inbox.get("folders", {}).items():
            use = (" " + f["use"]) if f.get("use") else ""
            out.append(('(\\HasNoChildren%s) "/" "%s"' % (use, name)).encode())
        return "OK", out

    def _box(self, name):
        n = name
        if n.startswith('"') and n.endswith('"'):
            n = n[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if n.upper() == "INBOX":
            return self.inbox
        return self.inbox.get("folders", {}).get(n)

    def select(self, folder="INBOX", readonly=False):
        b = self._box(folder)
        if b is None:
            return "NO", [b"Mailbox doesn't exist"]
        self.box = b
        LOG.append(("select", folder, readonly))
        return T.FakeIMAP.select(self, folder, readonly)

    def expunge(self):
        LOG.append(("expunge",))
        for u in [u for u, m in self.box["msgs"].items() if b"\\Deleted" in m["flags"]]:
            del self.box["msgs"][u]
        return "OK", [None]

    def uid(self, cmd, *args):
        c = cmd.upper()
        LOG.append(("uid", c) + tuple(str(a) for a in args))
        caps_ = self.inbox.get("caps", set())
        msgs = self.box["msgs"]
        if c == "SEARCH":
            crit = [x for x in args[1:]]
            if crit and str(crit[0]).upper() == "DELETED":
                return "OK", [" ".join(str(u) for u in sorted(u for u, m in msgs.items() if b"\\Deleted" in m["flags"])).encode()]
            if crit and str(crit[0]).upper() == "HEADER":
                want = crit[2].strip('"')
                return "OK", [" ".join(str(u) for u in sorted(u for u, m in msgs.items() if _msgid(m["raw"]) == want)).encode()]
            return T.FakeIMAP.uid(self, cmd, *args)
        if c == "FETCH" and "HEADER.FIELDS" in args[1]:
            uid = int(args[0])
            m = msgs.get(uid)
            if not m:
                return "OK", [None]
            line = b"Message-ID: " + _msgid(m["raw"]).encode() + b"\r\n\r\n"
            return "OK", [(b"1 (UID %d BODY[HEADER.FIELDS (MESSAGE-ID)] {%d}" % (uid, len(line)), line), b")"]
        if c in ("MOVE", "COPY"):
            if c == "MOVE" and "MOVE" not in caps_:
                raise imaplib.IMAP4.error(b"BAD Unknown command MOVE")
            if self.readonly:
                raise imaplib.IMAP4.error(b"mailbox is read-only")
            uid, dest = int(args[0]), self._box(args[1])
            if dest is None:
                return "NO", [b"[TRYCREATE] Mailbox doesn't exist"]
            m = msgs.get(uid)
            if not m:
                return "OK", [None]
            nu = dest["next"]
            dest["next"] += 1
            dest["msgs"][nu] = {"raw": m["raw"], "flags": set(m["flags"]) - {b"\\Deleted"}, "idate": m["idate"]}
            if c == "MOVE":
                del msgs[uid]
            if "UIDPLUS" in caps_:
                self._resp["COPYUID"] = [b"%d %d %d" % (dest["uv"], uid, nu)]
            return "OK", [None]
        if c == "STORE":
            if self.readonly:
                raise imaplib.IMAP4.error(b"mailbox is read-only")
            m = msgs.get(int(args[0]))
            fl = {x.encode() for x in re.findall(r"\\\w+", args[2])}
            if m is not None:
                if args[1].startswith("-"):
                    m["flags"] -= fl
                else:
                    m["flags"] |= fl
            return "OK", [None]
        if c == "EXPUNGE":
            if "UIDPLUS" not in caps_:
                raise imaplib.IMAP4.error(b"BAD UID EXPUNGE needs UIDPLUS")
            for u in [int(x) for x in str(args[0]).split(",")]:
                if u in msgs and b"\\Deleted" in msgs[u]["flags"]:
                    del msgs[u]
            return "OK", [None]
        return T.FakeIMAP.uid(self, cmd, *args)


# 假 cloud-mail：DELETE（照源码：/email/delete 只删登录用户名下的、要 email:delete 权限；/allEmail/delete 管理员物理删除）
def _cm_delete(self):
    from urllib.parse import parse_qs, urlparse
    u = urlparse(self.path)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    who = self._user()
    if not who:
        return self._j({"code": 401, "message": "身份认证失效，请重新登录"})
    CM["calls"].append(("DELETE " + u.path, dict(q)))
    ids = {int(x) for x in q.get("emailIds", "").split(",") if x.isdigit()}
    user = CM["users"][who]
    if u.path == "/api/email/delete":
        if user.get("no_del"):
            return self._j({"code": 403, "message": "权限不足"})
        own = user.get("addrs")
        mine = {i for i, _ in own} if own is not None else {1, 2}
        CM["emails"][:] = [e for e in CM["emails"] if not (e["emailId"] in ids and e["accountId"] in mine)]
        return self._j({"code": 200, "message": "success"})
    if u.path == "/api/allEmail/delete":
        if not user.get("admin"):
            return self._j({"code": 403, "message": "权限不足"})
        CM["emails"][:] = [e for e in CM["emails"] if e["emailId"] not in ids]
        return self._j({"code": 200, "message": "success"})
    self._j({"code": 404}, 404)


CMHandler.do_DELETE = _cm_delete


class TrashBase(Base):
    @classmethod
    def setUpClass(cls):
        Base.setUpClass()
        cls.imap2 = patch.object(imaplib, "IMAP4_SSL", TrashIMAP)
        cls.imap2.start()

    @classmethod
    def tearDownClass(cls):
        cls.imap2.stop()
        Base.tearDownClass()

    def setUp(self):
        Base.setUp(self)
        LOG[:] = []
        try:
            os.remove(state_path("data", "plugin_confirms.json"))
        except FileNotFoundError:
            pass
        journal.clear()
        agent_confirm.set_direct(True)
        store.q("DELETE FROM trashed")

    # ---- helpers ----
    def qq(self, caps_=("MOVE", "UIDPLUS"), folders=None, name="QQ"):
        box = new_box("authcode-1")
        box["caps"] = set(caps_)
        box["folders"] = folders if folders is not None else {"Deleted Messages": folder(61, "\\Trash"),
                                                               "Sent Messages": folder(62, "\\Sent")}
        SERVERS.setdefault("imap.qq.com", {})["12345@qq.com"] = box
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "imap", "preset": "qq", "user": "12345@qq.com",
                                                          "password": "authcode-1", "name": name})
        self.assertEqual(st, 200, r)
        return r["account"], box

    def seed(self, box, aid, *subjects, **kw):
        for s in subjects:
            put_mail(box, make_mail(s, ("张三", "zhangsan@example.com"), "正文：" + s), seen=kw.get("seen", False))
        self.sync_ok(aid)
        items = self.list_items("&account=" + aid)["items"]
        return {x["subject"]: x for x in items}

    def subjects_in(self, f):
        return sorted(email.message_from_bytes(m["raw"]).get("Subject") and
                      str(email.header.make_header(email.header.decode_header(email.message_from_bytes(m["raw"])["Subject"])))
                      for m in f["msgs"].values())

    def trash(self, mid, **kw):
        return self.js("POST", "/api/mail/trash", dict({"id": mid}, **kw))

    def untrash(self, mid):
        return self.js("POST", "/api/mail/untrash", {"id": mid})

    def ids(self, aid=""):
        return [x["id"] for x in self.list_items(("&account=" + aid) if aid else "")["items"]]

    def cmds(self, name):
        return [x for x in LOG if x[:2] == ("uid", name)]


# ============================================================== Gmail（XOAUTH2）
class GmailTest(TrashBase):
    def oauth_gmail(self, user="boss@gmail.com"):
        box = new_box("unused-pw")
        box.update(token="at-good", caps={"MOVE", "UIDPLUS", "X-GM-EXT-1"},
                   folders={"[Gmail]/All Mail": folder(70, "\\All"), CN_TRASH: folder(71, "\\Trash"),
                            "[Gmail]/Sent Mail": folder(72, "\\Sent")})
        SERVERS.setdefault("imap.gmail.com", {})[user] = box
        a = mail_pack.normalize_account({"kind": "imap", "preset": "gmail", "user": user, "name": "Gmail 工作"}, None, auth="oauth")
        store.put_account(a)
        return a, box

    def test_gmail_xoauth2_move_to_special_use_trash_and_undo(self):
        with patch.object(oauth, "access_token", return_value="at-good"):
            a, box = self.oauth_gmail()
            got = self.seed(box, a["id"], "报价确认", "周报")
            self.assertTrue(any(x[0] == "xoauth2" for x in LOG), "用 XOAUTH2 登录")
            mid = got["报价确认"]["id"]
            before = self.list_items()["unread"]
            st, r = self.trash(mid)
            self.assertEqual(st, 200, r)
            self.assertTrue(r["undoable"])
            self.assertFalse(r["permanent"])
            self.assertIn("[Gmail]/已删除邮件", r["msg"], "垃圾箱名按 \\Trash 特殊用途找到，中文名解码显示")
            self.assertEqual(r["unread"], before - 1)
            trash_box = box["folders"][CN_TRASH]
            self.assertEqual(len(trash_box["msgs"]), 1)
            self.assertEqual(len(box["msgs"]), 1, "收件箱只剩一封")
            self.assertTrue(self.cmds("MOVE"), "Gmail 用 MOVE")
            self.assertFalse(self.cmds("EXPUNGE"))
            self.assertFalse([x for x in LOG if x[0] == "expunge"])
            self.assertNotIn(mid, self.ids(), "列表里马上看不到")
            st, r2 = self.js("GET", "/api/mail/get?id=" + mid)
            self.assertEqual(st, 404)
            # 撤销：移回收件箱，邮件 id 不变
            st, r = self.untrash(mid)
            self.assertEqual(st, 200, r)
            self.assertTrue(r["restored"])
            self.assertEqual(r["id"], mid)
            self.assertEqual(len(trash_box["msgs"]), 0)
            self.assertEqual(len(box["msgs"]), 2)
            self.assertIn(mid, self.ids(), "回到列表，id 不变")
            st, r2 = self.js("GET", "/api/mail/get?id=" + mid)
            self.assertEqual(st, 200)
            self.assertIn("报价确认", r2["msg"]["text"])
            # 再同步：不重复、不当新邮件发事件
            self.emitted[:] = []
            self.sync_ok(a["id"])
            self.assertEqual(sorted(x["subject"] for x in self.list_items()["items"]), sorted(["报价确认", "周报"]))
            self.assertEqual(self.emitted, [], "移回来的不算新邮件")
            st, r = self.untrash(mid)
            self.assertEqual(st, 409, r)
            # 再删一次也行（新的 UID）
            st, r = self.trash(mid)
            self.assertEqual(st, 200, r)
            st, r = self.trash(mid)
            self.assertIn(st, (404, 409))

    def test_detail_says_trash_is_undoable(self):
        with patch.object(oauth, "access_token", return_value="at-good"):
            a, box = self.oauth_gmail()
            got = self.seed(box, a["id"], "A")
            st, r = self.js("GET", "/api/mail/get?id=" + got["A"]["id"])
            self.assertEqual(r["msg"]["trash"], {"can": True, "permanent": False, "note": "移到邮箱服务器的垃圾箱，可以撤销"})


# ============================================================== 普通 IMAP
class ImapTest(TrashBase):
    def test_move_and_name_fallback_without_special_use(self):
        """163 这类：LIST 没有 \\Trash 标记，按常见名字「已删除」（UTF-7）认出来；有 MOVE。"""
        a, box = self.qq(folders={imap_src.utf7_encode("已删除"): folder(80), imap_src.utf7_encode("垃圾邮件"): folder(81)})
        got = self.seed(box, a["id"], "A", "B")
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertIn("已删除", r["msg"])
        self.assertEqual(len(box["folders"][imap_src.utf7_encode("已删除")]["msgs"]), 1)
        self.assertEqual(len(box["folders"][imap_src.utf7_encode("垃圾邮件")]["msgs"]), 0, "不会错移到垃圾邮件")
        self.assertEqual(r["mode"], "move")

    def test_no_move_with_uidplus_copies_and_uid_expunges_only_this_one(self):
        a, box = self.qq(caps_=("UIDPLUS",))
        got = self.seed(box, a["id"], "A", "B")
        other = max(box["msgs"])
        box["msgs"][other]["flags"].add(b"\\Deleted")   # 别的客户端标了删除、还没清除的信
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(r["mode"], "copy")
        self.assertFalse(self.cmds("MOVE"))
        self.assertTrue(self.cmds("COPY"))
        self.assertTrue(self.cmds("EXPUNGE"), "有 UIDPLUS：UID EXPUNGE 只清这一封")
        self.assertFalse([x for x in LOG if x[0] == "expunge"], "不用整箱 EXPUNGE")
        self.assertIn(other, box["msgs"], "别的标了删除的信没被清掉")
        self.assertEqual(len(box["folders"]["Deleted Messages"]["msgs"]), 1)
        st, r = self.untrash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertTrue(r["restored"])
        self.assertEqual(len(box["folders"]["Deleted Messages"]["msgs"]), 0)
        self.assertIn(got["A"]["id"], self.ids())

    def test_no_move_no_uidplus_safe_expunge_when_only_this_one(self):
        a, box = self.qq(caps_=())
        got = self.seed(box, a["id"], "A", "B")
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(r["mode"], "copy")
        self.assertTrue(self.cmds("SEARCH"))
        self.assertTrue([x for x in LOG if x[0] == "expunge"], "只有这一封标了删除：可以 EXPUNGE")
        self.assertEqual(len(box["msgs"]), 1)
        # 撤销：垃圾箱里没 COPYUID（没有 UIDPLUS）→ 按 Message-ID 找回；移回后的新 UID 也按 Message-ID 找
        st, r = self.untrash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertTrue(r["restored"])
        self.assertEqual(len(box["msgs"]), 2)
        self.assertEqual(len(box["folders"]["Deleted Messages"]["msgs"]), 0)
        self.assertTrue([x for x in self.cmds("SEARCH") if "HEADER" in x], "按 Message-ID 搜")

    def test_no_move_no_uidplus_other_deleted_flags_left_alone(self):
        a, box = self.qq(caps_=())
        got = self.seed(box, a["id"], "A", "B")
        other = max(box["msgs"])
        box["msgs"][other]["flags"].add(b"\\Deleted")
        n_before = len(box["msgs"])
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertEqual(r["mode"], "flagged")
        self.assertIn("没有清除", r["msg"])
        self.assertFalse([x for x in LOG if x[0] == "expunge"], "收件箱里还有别的标了删除的：绝不 EXPUNGE")
        self.assertEqual(len(box["msgs"]), n_before, "一封都没真删")
        orig = [u for u, m in box["msgs"].items() if b"\\Deleted" in m["flags"] and u != other]
        self.assertEqual(len(orig), 1)
        self.assertEqual(len(box["folders"]["Deleted Messages"]["msgs"]), 1)
        self.assertNotIn(got["A"]["id"], self.ids())
        # 撤销：去掉原信的 \Deleted，垃圾箱副本标删除（没 UIDPLUS 不清），原 skey 放回
        st, r = self.untrash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertTrue(r["restored"])
        self.assertNotIn(b"\\Deleted", box["msgs"][orig[0]]["flags"])
        self.assertIn(b"\\Deleted", box["msgs"][other]["flags"], "别人的删除标记不动")
        self.assertTrue(all(b"\\Deleted" in m["flags"] for m in box["folders"]["Deleted Messages"]["msgs"].values()))
        self.assertIn(got["A"]["id"], self.ids())
        self.sync_ok(a["id"])
        self.assertEqual(sorted(x["subject"] for x in self.list_items()["items"]), ["A", "B"])

    def test_no_trash_folder_refuses_and_touches_nothing(self):
        a, box = self.qq(folders={"Archive": folder(90), "Junk": folder(91, "\\Junk")})
        got = self.seed(box, a["id"], "A")
        raw_before = {u: (m["raw"], set(m["flags"])) for u, m in box["msgs"].items()}
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 400, r)
        self.assertIn("找不到垃圾箱", r["msg"])
        self.assertIn("没有删除", r["msg"])
        self.assertFalse(self.cmds("MOVE") + self.cmds("COPY") + self.cmds("STORE") + self.cmds("EXPUNGE"))
        self.assertFalse([x for x in LOG if x[0] == "expunge"])
        self.assertEqual({u: (m["raw"], set(m["flags"])) for u, m in box["msgs"].items()}, raw_before, "服务器上一点没动")
        self.assertIn(got["A"]["id"], self.ids(), "本地也还在")

    def test_undo_when_trash_emptied_or_uidvalidity_changed(self):
        a, box = self.qq()
        got = self.seed(box, a["id"], "A", "B")
        tb = box["folders"]["Deleted Messages"]
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200)
        # 垃圾箱 UIDVALIDITY 变了（服务器重建过）：COPYUID 给的 UID 不能用，按 Message-ID 找回
        tb["uv"] += 1
        st, r = self.untrash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        # 再删，然后清空垃圾箱：撤销 410，本地记录还在（还能重试不会误报）
        st, r = self.trash(got["B"]["id"])
        self.assertEqual(st, 200)
        tb["msgs"].clear()
        st, r = self.untrash(got["B"]["id"])
        self.assertEqual(st, 410, r)
        self.assertIn("垃圾箱里找不到", r["msg"])
        self.assertNotIn(got["B"]["id"], self.ids())

    def test_gone_on_server_just_removes_locally(self):
        a, box = self.qq()
        got = self.seed(box, a["id"], "A")
        box["msgs"].clear()
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200, r)
        self.assertFalse(r["undoable"])
        self.assertIn("服务器上已经没有", r["msg"])
        self.assertFalse(self.cmds("MOVE"))
        self.assertNotIn(got["A"]["id"], self.ids())

    def test_uidvalidity_changed_refuses(self):
        a, box = self.qq()
        got = self.seed(box, a["id"], "A")
        box["uv"] += 5
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 502, r)
        self.assertIn("立即同步", r["msg"])
        self.assertFalse(self.cmds("MOVE"))

    def test_folder_helpers(self):
        self.assertEqual(imap_src.utf7_decode(imap_src.utf7_encode("[Gmail]/已删除邮件")), "[Gmail]/已删除邮件")
        self.assertEqual(imap_src.utf7_decode("&XfJT0ZAB-"), "已发送")
        self.assertEqual(imap_src.utf7_decode("A&-B"), "A&B")
        f = imap_src.parse_list([b'(\\HasNoChildren) "/" "INBOX"', b'(\\Noselect \\Trash) "/" "X"',
                                 (b'(\\HasNoChildren \\Trash) "/" {5}', b"Bin 1"), b'(\\HasNoChildren) "." Trash'])
        self.assertEqual(imap_src.pick_trash(f), "Bin 1", "带 \\Trash 的字面量名字；\\Noselect 的不选")
        self.assertEqual(imap_src.pick_trash(imap_src.parse_list([b'() "/" "INBOX"', b'() "." "INBOX.Trash"'])), "INBOX.Trash")
        self.assertEqual(imap_src.pick_trash(imap_src.parse_list([b'() "/" "INBOX"', b'(\\Junk) "/" "Spam"'])), "")
        self.assertEqual(imap_src.quote_box('a"b\\c'), '"a\\"b\\\\c"')


# ============================================================== cloud-mail：只有永久删除
class CloudMailTest(TrashBase):
    def add_cm(self, admin=False, own=None, **kw):
        CM["users"]["me@cm.example"] = dict({"pw": "cm-pass-1", "admin": admin}, **({"addrs": own} if own is not None else {}))
        body = dict({"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example", "password": "cm-pass-1",
                     "name": "云邮"}, **kw)
        st, r = self.js("POST", "/api/mail/account/save", body)
        self.assertEqual(st, 200, r)
        return r["account"]

    def test_permanent_delete_needs_confirm_and_has_no_undo(self):
        a = self.add_cm(cm_all=False)
        cm_mail(11, "第一封")
        cm_mail(12, "第二封")
        self.sync_ok(a["id"])
        items = {x["subject"]: x for x in self.list_items()["items"]}
        mid = items["第一封"]["id"]
        st, r = self.js("GET", "/api/mail/get?id=" + mid)
        self.assertTrue(r["msg"]["trash"]["permanent"])
        self.assertIn("永久", r["msg"]["trash"]["note"])
        st, r = self.trash(mid)
        self.assertEqual(st, 409, r)
        self.assertEqual(r["code"], "need_confirm")
        self.assertTrue(r["permanent"])
        self.assertFalse([c for c in CM["calls"] if c[0].startswith("DELETE")], "没确认一个删除请求都没发")
        st, r = self.trash(mid, confirm="yes")
        self.assertEqual(st, 409, "confirm 要是 true")
        st, r = self.trash(mid, confirm=True)
        self.assertEqual(st, 200, r)
        self.assertTrue(r["permanent"])
        self.assertFalse(r["undoable"])
        self.assertIn("永久删除", r["msg"])
        dels = [c for c in CM["calls"] if c[0].startswith("DELETE")]
        self.assertEqual(dels, [("DELETE /api/email/delete", {"emailIds": "11"})])
        self.assertEqual([e["emailId"] for e in CM["emails"]], [12])
        self.assertNotIn(mid, self.ids())
        st, r = self.untrash(mid)
        self.assertEqual(st, 404, r)
        self.sync_ok(a["id"])
        self.assertEqual([x["subject"] for x in self.list_items()["items"]], ["第二封"], "同步也不会回来")

    def test_admin_all_addresses_other_users_mail_uses_all_email_delete(self):
        a = self.add_cm(admin=True, own=[(1, "me@cm.example")])
        cm_mail(21, "我的", acc=1, to="me@cm.example")
        cm_mail(22, "别人的", acc=5, to="bob@cm.example")
        self.sync_ok(a["id"])
        items = {x["subject"]: x for x in self.list_items()["items"]}
        st, r = self.trash(items["别人的"]["id"], confirm=True)
        self.assertEqual(st, 200, r)
        self.assertIn(("DELETE /api/allEmail/delete", {"emailIds": "22"}), CM["calls"])
        st, r = self.trash(items["我的"]["id"], confirm=True)
        self.assertEqual(st, 200, r)
        self.assertIn(("DELETE /api/email/delete", {"emailIds": "21"}), CM["calls"])
        self.assertEqual(CM["emails"], [])

    def test_permission_refused_is_chinese_and_keeps_cache(self):
        a = self.add_cm(admin=False, own=[(1, "me@cm.example")], cm_all=False)
        CM["users"]["me@cm.example"]["no_del"] = True
        cm_mail(31, "删不掉")
        self.sync_ok(a["id"])
        mid = self.list_items()["items"][0]["id"]
        logins = CM["logins"]
        st, r = self.trash(mid, confirm=True)
        self.assertEqual(st, 400, r)
        self.assertIn("cloud-mail 拒绝删除", r["msg"])
        self.assertIn("邮件删除", r["msg"])
        self.assertEqual(CM["logins"], logins, "权限不足不当令牌过期反复重登")
        self.assertIn(mid, self.ids())


# ============================================================== Agent 能力 mail.trash
class AgentTest(TrashBase):
    def setUp(self):
        TrashBase.setUp(self)
        self.a, self.box = self.qq()
        self.got = self.seed(self.box, self.a["id"], "A", "B")

    def test_privacy_gate_handoff_direct_journal_and_undo(self):
        mid = self.got["A"]["id"]
        code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": mid})
        self.assertEqual(code, 403, out)
        self.assertIn("允许", out["msg"])
        self.assertEqual(len(self.box["msgs"]), 2, "没读取权限：一封没动")
        self.assertEqual(caps.call("plugin:visit_log", "mail.trash", {"id": mid})[0], 403, "插件 cross_write")
        self.assertEqual(caps.call("pack:files", "mail.trash", {"id": mid})[1].get("error"), "cross_write")
        # 用户把这封交给 Agent：这封能删（能撤销 + 总开关开着 = 直接做）；别的 Agent、别的邮件不行
        handoff_mod.handoff("mail", self.aid, "帮我删掉", [{"type": "mail", "id": mid, "name": "A"}])
        self.assertEqual(caps.call("agent:" + self.aid2, "mail.trash", {"id": mid})[0], 403)
        self.assertEqual(caps.call("agent:" + self.aid, "mail.trash", {"id": self.got["B"]["id"]})[0], 403)
        code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": mid})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["undoable"])
        self.assertIn("垃圾箱", out["msg"])
        self.assertEqual(len(self.box["folders"]["Deleted Messages"]["msgs"]), 1)
        e = [x for x in journal.listing(100)["items"] if x["cap"] == "mail.trash"][0]
        self.assertTrue(e["can_undo"], e)
        self.assertIn("移到了垃圾箱", e["summary"])
        self.assertNotIn("正文", e["summary"])
        with open(os.path.join(store.root(), "access.log"), encoding="utf-8") as f:
            self.assertIn(self.aid + " mail.trash " + mid, f.read())
        # 用户在首页撤销 -> 移回收件箱
        st, r = self.js("POST", "/api/agent-actions/undo", {"id": e["id"]})
        self.assertEqual(st, 200, r)
        self.assertIn("移回收件箱", r["msg"])
        self.assertIn(mid, self.ids())
        self.assertEqual(len(self.box["folders"]["Deleted Messages"]["msgs"]), 0)
        st, r = self.js("POST", "/api/agent-actions/undo", {"id": e["id"]})
        self.assertEqual(st, 409)

    def test_undo_after_user_already_restored_is_409_and_trash_emptied_410(self):
        store.save_settings({"agent_read": True})
        mid = self.got["A"]["id"]
        self.assertEqual(caps.call("agent:" + self.aid, "mail.trash", {"id": mid})[0], 200)
        e = [x for x in journal.listing(100)["items"] if x["cap"] == "mail.trash"][0]
        self.assertEqual(self.untrash(mid)[0], 200)   # 用户在提示条上点了撤销
        st, r = self.js("POST", "/api/agent-actions/undo", {"id": e["id"]})
        self.assertEqual(st, 409, r)
        self.assertIn("已经移回", r["msg"])
        mid2 = self.got["B"]["id"]
        self.assertEqual(caps.call("agent:" + self.aid, "mail.trash", {"id": mid2})[0], 200)
        e2 = [x for x in journal.listing(100)["items"] if x["cap"] == "mail.trash" and x["ref"]["id"] == mid2][0]
        self.box["folders"]["Deleted Messages"]["msgs"].clear()
        st, r = self.js("POST", "/api/agent-actions/undo", {"id": e2["id"]})
        self.assertEqual(st, 410, r)

    def test_switch_off_asks_then_runs(self):
        store.save_settings({"agent_read": True})
        agent_confirm.set_direct(False)
        mid = self.got["A"]["id"]
        code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": mid})
        self.assertEqual(code, 202, out)
        self.assertEqual(len(self.box["msgs"]), 2)
        st, r = self.js("POST", "/api/agent-confirm/decide", {"id": out["confirm_id"], "op": "approve"})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(len(self.box["msgs"]), 1)

    def test_cloudmail_always_asks_with_delete_and_record_not_undoable(self):
        store.save_settings({"agent_read": True})
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1"}
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                          "password": "cm-pass-1", "name": "云邮", "cm_all": False})
        cmid = r["account"]["id"]
        cm_mail(41, "云上的信")
        self.sync_ok(cmid)
        mid = [x for x in self.list_items("&account=" + cmid)["items"]][0]["id"]
        code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": mid})
        self.assertEqual(code, 202, out)
        with open(state_path("data", "plugin_confirms.json"), encoding="utf-8") as f:
            rec = json.load(f)[out["confirm_id"]]
        self.assertEqual(rec["why_kind"], "delete")
        self.assertFalse([c for c in CM["calls"] if c[0].startswith("DELETE")], "等确认，没删")
        # 拒绝：不删
        st, r = self.js("POST", "/api/agent-confirm/decide", {"id": out["confirm_id"], "op": "deny"})
        self.assertEqual(r["status"], "denied")
        self.assertEqual(len(CM["emails"]), 1)
        # 再问、允许这一次：永久删除，记录标「不能撤销」
        code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": mid})
        self.assertEqual(code, 202)
        st, r = self.js("POST", "/api/agent-confirm/decide", {"id": out["confirm_id"], "op": "approve"})
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(CM["emails"], [])
        e = [x for x in journal.listing(100)["items"] if x["cap"] == "mail.trash"][0]
        self.assertFalse(e["can_undo"])
        self.assertIn("永久", e["summary"])
        self.assertIn("撤销不了", e["reason"])
        # IMAP 的照样直接做（ask_if 只对 cloud-mail 那一次）
        self.assertEqual(caps.call("agent:" + self.aid, "mail.trash", {"id": self.got["A"]["id"]})[0], 200)

    def test_second_guard_and_tool_listing(self):
        """内核 ask_if 之外的第二道保险：handler 里 Agent 没确认过就拒永久删除；工具清单标出「有时要问」。"""
        store.save_settings({"agent_read": True})
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1"}
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                          "password": "cm-pass-1", "name": "云邮", "cm_all": False})
        cm_mail(51, "x")
        self.sync_ok(r["account"]["id"])
        mid = self.list_items("&account=" + r["account"]["id"])["items"][0]["id"]
        cap = caps.get("mail.trash")
        with patch.dict(cap, {"ask_if": None}):
            code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": mid})
        self.assertEqual(code, 403, out)
        self.assertEqual(len(CM["emails"]), 1)
        with patch.dict(cap, {"ask_if": lambda a: 1 / 0}):   # ask_if 出错按「要问」
            code, out = caps.call("agent:" + self.aid, "mail.trash", {"id": self.got["A"]["id"]})
        self.assertEqual(code, 202, out)
        from wbcore.plugins import agent_tools
        row = [x for x in agent_tools.tools(self.aid)["tools"] if x["capability"] == "mail.trash"][0]
        self.assertFalse(row["needs_confirm"])
        self.assertTrue(row["maybe_confirm"])
        self.assertTrue(caps.public(cap)["undoable"])
        self.assertTrue(caps.public(cap)["ask_if"])
        with self.assertRaises(ValueError):
            caps.register("zz.bad_askif", lambda a, c: {}, "core", mode="read", ask_if=lambda a: None)
        self.assertIsNone(caps.get("zz.bad_askif"))


# ============================================================== 接口安全
class RouteTest(TrashBase):
    def test_auth_xwb_origin_size_and_shape(self):
        a, box = self.qq()
        got = self.seed(box, a["id"], "A")
        mid = got["A"]["id"]
        for path in ("/api/mail/trash", "/api/mail/untrash"):
            self.assertEqual(self.req("POST", path, {"id": mid}, auth=False)[0], 401, path)
            self.assertEqual(self.req("POST", path, {"id": mid}, xwb=False)[0], 403, path)
            self.assertEqual(self.req("POST", path, {"id": mid}, headers={"Origin": "https://evil.example"})[0], 403, path)
            self.assertEqual(self.req("POST", path, {"id": mid}, headers={"Sec-Fetch-Site": "cross-site"})[0], 403, path)
            self.assertEqual(self.req("POST", path, b'{"id":"' + b"x" * 70000 + b'"}',
                                      headers={"Content-Type": "application/json"})[0], 413, path)
            self.assertEqual(self.js("POST", path, {"id": "../etc"})[0], 400, path)
            self.assertEqual(self.js("POST", path, {"id": mid, "folder": "INBOX"})[0], 400, path + " 多了字段")
            tok = chat_mod.agent_tokens()[self.aid]
            self.assertEqual(self.req("POST", path, {"id": mid}, auth=False, xwb=False,
                                      headers={"Authorization": "Bearer " + tok})[0], 401, path + " Agent 令牌")
        self.assertEqual(len(box["msgs"]), 1, "被拒的请求一封没动")
        self.assertEqual(self.trash("m" + "0" * 23)[0], 404)
        self.assertEqual(self.untrash("m" + "0" * 23)[0], 404)

    def test_live_bump_and_concurrent_double_click(self):
        a, box = self.qq()
        got = self.seed(box, a["id"], "A")
        seq = changes.since(0, changes.EPOCH)[2]
        st, r = self.trash(got["A"]["id"])
        self.assertEqual(st, 200)
        _, items, _ = changes.since(seq, changes.EPOCH)
        self.assertIn("mail", [x["type"] for x in items], "收件箱、首页未读卡片会跟着变")
        self.assertIn(got["A"]["id"], [x["id"] for x in items if x["type"] == "mail"])
        trash._enter(got["A"]["id"])
        try:
            st, r = self.untrash(got["A"]["id"])
            self.assertEqual(st, 409, "同一封正在处理")
        finally:
            trash._leave(got["A"]["id"])
        st, r = self.untrash(got["A"]["id"])
        self.assertEqual(st, 200, r)

    def test_static_and_page(self):
        self.assertEqual(views.ASSET_VER, "20261205mn1")
        html = views.mail_html()
        for k in ('id="wbmRdDel"', 'id="wbmUndo"', 'id="wbmUndoBtn"', "/static/mail.js?v=20261205mn1", "/static/mail.css?v=20261205mn1"):
            self.assertIn(k, html)
        with open(os.path.join(os.path.dirname(mail_pack.__file__), "static", "mail.js"), encoding="utf-8") as fh:
            js = fh.read()
        self.assertIn("/api/mail/untrash", js)
        self.assertIn("confirm: true", js)
        for bad in ("=>", "let ", "const ", "`"):
            self.assertNotIn(bad, js, "ES5：" + bad)

    def test_trashed_rows_expire_and_purge_with_account(self):
        a, box = self.qq()
        got = self.seed(box, a["id"], "A", "B")
        self.assertEqual(self.trash(got["A"]["id"])[0], 200)
        self.assertIsNotNone(store.trashed_get(got["A"]["id"]))
        self.assertEqual(store.sweep_trashed(time.time() + store.TRASH_KEEP + 10), 1)
        self.assertIsNone(store.trashed_get(got["A"]["id"]))
        self.assertEqual(self.untrash(got["A"]["id"])[0], 404)
        self.assertEqual(self.trash(got["B"]["id"])[0], 200)
        self.assertEqual(self.js("POST", "/api/mail/account/delete", {"id": a["id"]})[0], 200)
        self.assertIsNone(store.trashed_get(got["B"]["id"]), "删账号连删除记录一起清")


# ============================================================== 浏览器：删除 → 撤销提示条；cloud-mail 先确认
@unittest.skipIf(sync_playwright is None, "没有 playwright")
class BrowserTest(TrashBase):
    def test_delete_undo_bar_and_cloudmail_confirm_desktop_mobile(self):
        os.makedirs(SHOTS, exist_ok=True)
        a, box = self.qq()
        CM["users"]["me@cm.example"] = {"pw": "cm-pass-1"}
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                          "password": "cm-pass-1", "name": "云邮", "cm_all": False})
        cmid = r["account"]["id"]
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        with sync_playwright() as p:
            br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
            for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                put_mail(box, make_mail("报价确认 " + name, ("张三", "zhangsan@example.com"), "您好"))
                self.sync_ok(a["id"])
                cm_mail(70 if name == "desktop" else 80, "云上的信 " + name)
                self.sync_ok(cmid)
                ctx = br.new_context(viewport=vp, device_scale_factor=1 if name == "desktop" else 2)
                ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                pg = ctx.new_page()
                errs = []
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.goto("http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1" % self.port)
                pg.wait_for_selector(".wbm-row", timeout=10000)
                pg.locator(".wbm-row", has_text="报价确认 " + name).click()
                pg.wait_for_selector("#wbmRdMask.open #wbmRdDel:not([disabled])", timeout=10000)
                pg.wait_for_timeout(500)
                pg.screenshot(path=os.path.join(SHOTS, "trash-%s-read.png" % name))
                foot = pg.evaluate("(() => {var f=document.querySelector('.wbm-rd-f');var r=f.getBoundingClientRect();"
                                   "return [r.right <= innerWidth + 1, [].every.call(f.querySelectorAll('.wbm-btn'), function(b){"
                                   "return b.scrollWidth <= b.clientWidth + 1;})];})()")
                self.assertEqual(foot, [True, True], "按钮不溢出、文字不被截")
                pg.locator("#wbmRdDel").click()
                pg.wait_for_selector("#wbmUndo:not([hidden])", timeout=10000)
                self.assertIn("已移到", pg.locator("#wbmUndoT").inner_text())
                self.assertEqual(pg.locator(".wbm-row", has_text="报价确认 " + name).count(), 0)
                pg.wait_for_timeout(400)
                pg.screenshot(path=os.path.join(SHOTS, "trash-%s-undo-bar.png" % name))
                self.assertFalse(pg.evaluate("document.documentElement.scrollWidth > innerWidth + 1"), "没有横向溢出")
                pg.locator("#wbmUndoBtn").click()
                pg.wait_for_selector(".wbm-row:has-text('报价确认 %s')" % name, timeout=10000)
                self.assertTrue(pg.locator("#wbmUndo").is_hidden())
                self.assertEqual(len(box["folders"]["Deleted Messages"]["msgs"]), 0)
                # cloud-mail：先弹确认（永久删除），确认后才删、没有撤销条
                pg.locator(".wbm-row", has_text="云上的信 " + name).click()
                pg.wait_for_selector("#wbmRdMask.open #wbmRdDel:not([disabled])", timeout=10000)
                pg.locator("#wbmRdDel").click()
                pg.wait_for_selector("#wbmCfMask.open", timeout=5000)
                pg.wait_for_timeout(500)
                self.assertIn("永久", pg.locator("#wbmCfBody").inner_text())
                self.assertIn("找不回来", pg.locator("#wbmCfBody").inner_text())
                self.assertEqual(pg.locator("#wbmCfOk").inner_text(), "永久删除")
                pg.screenshot(path=os.path.join(SHOTS, "trash-%s-cloudmail-confirm.png" % name))
                self.assertFalse([c for c in CM["calls"] if c[0].startswith("DELETE")], "确认前没删")
                pg.locator("#wbmCfOk").click()
                pg.wait_for_selector("#wbmCfMask.open", state="detached", timeout=10000)
                pg.wait_for_timeout(600)
                self.assertTrue(pg.locator("#wbmUndo").is_hidden(), "永久删除不出撤销条")
                self.assertEqual(pg.locator(".wbm-row", has_text="云上的信 " + name).count(), 0)
                self.assertTrue([c for c in CM["calls"] if c[0].startswith("DELETE")])
                CM["calls"][:] = []
                self.assertEqual(errs, [], errs)
                ctx.close()
            br.close()


if __name__ == "__main__":
    unittest.main()
