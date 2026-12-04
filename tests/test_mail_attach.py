import sys as _sys  # 测试在 tests/ 下：把仓库根加进 sys.path，并作为基准路径
from pathlib import Path as _Path
REPO_ROOT = _Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in _sys.path:
    _sys.path.insert(0, str(REPO_ROOT))
# 邮件附件和转发（2026-12-02 第二版）：上传（流式）、从快传选、回复 / 转发带原信附件、三种发信通道
# （IMAP 授权码 SMTP、Gmail XOAUTH2 SMTP、cloud-mail 接口）都带上附件。复用 test_mail_send 的假 SMTP / 假 IMAP / 假 cloud-mail。
import tests.test_mail_pack as T   # noqa: F401  先设 WB_STATE_DIR 再导入 app
import base64
import email
import email.policy
import json
import os
import socket
import stat
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote

import tests.test_mail_send as TS
from tests.test_mail_pack import CM, SERVERS, make_mail, put_mail, sync_playwright, SHOTS
from tests.test_mail_send import SendBase, APPENDED
from wbcore import chat as chat_mod
from wbcore.plugins import capabilities as caps
from wbcore.plugins import handoff as handoff_mod
from wbcore.plugins import packs as ext
from packs.mail import attach, drafts, draftweb, sender, store, views

PDF = b"%PDF-1.4\n" + b"\x00\x01\x02 binary \xff\xfe" * 40
XLSX = b"PK\x03\x04" + b"sheet-data" * 50
CN_NAME = "二〇二六年度采购合同（最终版）-附件一：价格清单及交付计划.xlsx"


class AttBase(SendBase):
    def setUp(self):
        SendBase.setUp(self)
        attach._last_sweep["at"] = 0
        if os.path.isdir(attach.att_dir()):
            for n in os.listdir(attach.att_dir()):
                p = os.path.join(attach.att_dir(), n)
                if os.path.isfile(p):
                    os.remove(p)
            for n in os.listdir(os.path.join(attach.att_dir(), "tmp")):
                os.remove(os.path.join(attach.att_dir(), "tmp", n))

    def upload(self, did, name, data, headers=None, auth=True, xwb=True):
        h = {"Content-Type": "application/octet-stream"}
        h.update(headers or {})
        return self.js("POST", "/api/mail/att/upload?draft=%s&name=%s" % (did, quote(name)), data, headers=h, auth=auth, xwb=xwb)

    def att_files(self):
        d = attach.att_dir()
        return sorted(n for n in os.listdir(d) if os.path.isfile(os.path.join(d, n))) if os.path.isdir(d) else []

    def mail_with_att(self, subject="12 月合同", name=CN_NAME, data=XLSX, acct_user="12345@qq.com", host="imap.qq.com"):
        box = SERVERS[host][acct_user]
        uid = put_mail(box, make_mail(subject, ("张三", "zhangsan@example.com"), "李四：\n合同见附件，请盖章回传。", att=(name, data)))
        aid = next(a["id"] for a in store.accounts() if a["user"] == acct_user)
        self.sync_ok(aid)
        m = next(x for x in self.list_items("&account=" + aid)["items"] if x["subject"] == subject)
        return m, uid

    def atts_of(self, sess):
        msg = email.message_from_bytes(sess["data"], policy=email.policy.default)
        return msg, [(p.get_filename(), p.get_content_type(), p.get_payload(decode=True)) for p in msg.iter_attachments()]

    def raw_post(self, path, length, body=b"", extra=""):
        """手写请求：Content-Length 很大但只发一点（看服务器是不是读之前就拒）。"""
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        s.sendall(("POST %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nCookie: wb_sess=%s\r\nX-WB: 1\r\nContent-Type: application/octet-stream\r\n"
                   "Content-Length: %d\r\n%s\r\n" % (path, self.port, self.token, length, extra)).encode() + body)
        buf = b""
        while True:
            try:
                b = s.recv(65536)
            except socket.timeout:
                break
            if not b:
                break
            buf += b
        s.close()
        head, _, body = buf.partition(b"\r\n\r\n")
        return int(head.split(b" ")[1]), json.loads(body.decode("utf-8") or "{}")


# ============================================================== 上传 + 三种通道
class UploadSendTest(AttBase):
    def test_upload_chinese_name_imap_smtp_multipart(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        d = self.user_draft(a["id"], subject="合同和报价", text="见附件")
        st, r = self.upload(d["id"], CN_NAME, XLSX)
        self.assertEqual(st, 200, r)
        self.assertEqual(r["att"]["name"], CN_NAME)
        self.assertEqual(r["att"]["size"], len(XLSX))
        self.assertEqual(r["draft"]["rev"], d["rev"] + 1, "加附件 = 草稿改了一版")
        st, r = self.upload(d["id"], "报价单.PDF", PDF)
        self.assertEqual(st, 200, r)
        self.assertEqual(r["att"]["name"], "报价单.pdf")
        files = self.att_files()
        self.assertEqual(len(files), 2)
        for n in files:
            self.assertRegex(n, r"^[0-9a-f]{32}$", "磁盘上的名字只用随机 id")
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(attach.att_dir(), n)).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(attach.att_dir()).st_mode), 0o700)
        # 确认框列出附件名和合计大小
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})
        self.assertEqual(st, 200, r)
        c = r["confirm"]
        self.assertEqual([x["name"] for x in c["atts"]], [CN_NAME, "报价单.pdf"])
        self.assertEqual(c["att_size"], len(XLSX) + len(PDF))
        st, r = self.js("POST", "/api/mail/draft/send", {"id": d["id"], "confirm": c["token"]})
        self.assertEqual(st, 200, r)
        s = self.smtp_ssl.sent()[0]
        raw = s["data"].decode("utf-8", "replace")
        self.assertIn("multipart/mixed", raw)
        self.assertIn("filename*0*=utf-8''", raw, "中文文件名用 RFC 2231（长名字分段）")
        self.assertNotIn("=?utf-8?q?vnd", raw, "长 MIME 类型不能被折成编码字")
        msg, atts = self.atts_of(s)
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), "见附件")
        self.assertEqual(atts[0], (CN_NAME, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", XLSX))
        self.assertEqual(atts[1], ("报价单.pdf", "application/pdf", PDF))
        # 老客户端看的 Content-Type name 也是这个名字
        pc = email.message_from_bytes(s["data"], policy=email.policy.compat32)
        names = [email.utils.collapse_rfc2231_value(p.get_param("name")) for p in pc.walk() if p.get_param("name")]
        self.assertEqual(names, [CN_NAME, "报价单.pdf"])
        # 发出后附件文件马上删，记录里留名字
        self.assertEqual(self.att_files(), [])
        dd = drafts.get(d["id"])
        self.assertEqual([x["name"] for x in dd["atts"]], [CN_NAME, "报价单.pdf"])
        self.assertTrue(all(x.get("gone") for x in dd["atts"]))
        for t in list(sender._appenders):
            t.join(5)
        self.assertEqual(len(APPENDED), 1)
        self.assertIn(b"multipart/mixed", APPENDED[0]["raw"], "存进已发送的也带附件")

    def test_gmail_xoauth2_with_attachment(self):
        a = self.oauth_gmail()
        self.smtp_ssl.tokens.add(("boss@gmail.com", "at-good"))
        d = self.user_draft(a["id"], subject="Invoice")
        self.assertEqual(self.upload(d["id"], "发票 2026-12.pdf", PDF)[0], 200)
        c, (st, r) = self.send(d["id"])
        self.assertEqual(st, 200, r)
        s = self.smtp_ssl.sent()[0]
        self.assertEqual(s["auth"][0], "XOAUTH2")
        _, atts = self.atts_of(s)
        self.assertEqual(atts, [("发票 2026-12.pdf", "application/pdf", PDF)])

    def test_cloudmail_attachments_format_and_limit(self):
        CM["users"]["me@cm.example"] = {"pw": "cmpw"}
        T.cm_mail(21, "合同草案", att=("合同草案.pdf", PDF, "att/abc123.pdf"))
        st, r = self.js("POST", "/api/mail/account/save", {"kind": "cloudmail", "base": self.cm_base, "user": "me@cm.example",
                                                          "password": "cmpw", "name": "公司"})
        a = r["account"]
        self.sync_ok(a["id"])
        m = self.list_items("&account=" + a["id"])["items"][0]
        # 转发：带原信附件（cloud-mail 去 /oss/<key> 取）+ 一个上传的
        st, r = self.js("GET", "/api/mail/draft/seed?forward=" + m["id"])
        self.assertEqual(st, 200, r)
        sd = r["seed"]
        self.assertEqual(sd["subject"], "Fwd: 合同草案")
        self.assertEqual([x["on"] for x in sd["src_atts"]], [True], "转发默认带原信附件")
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "legal@x.cn", "subject": sd["subject"],
                                                        "text": "请法务看一下\n" + sd["text"], "forward_of": m["id"]})
        self.assertEqual(st, 200, r)
        did = r["draft"]["id"]
        self.assertEqual(self.upload(did, "批注.docx", b"PK\x03\x04docx")[0], 200)
        c, (st, r) = self.send(did)
        self.assertEqual(st, 200, r)
        b = CM["sent"][-1]
        self.assertEqual((b["sendType"], b["emailId"]), ("", 0), "转发不是回复")
        got = [(x["filename"], x["contentType"], base64.b64decode(x["content"])) for x in b["attachments"]]
        self.assertEqual(got, [("合同草案.pdf", "application/pdf", PDF),
                               ("批注.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK\x03\x04docx")])
        for x in b["attachments"]:
            self.assertEqual(x["type"], x["contentType"], "saveSendAtt 用 type 存 mimeType")
            self.assertEqual(x["size"], len(base64.b64decode(x["content"])))
            self.assertFalse(x["content"].startswith("data:"))
        # cloud-mail 一封最多 10 个附件：确认前就说清楚
        d2 = self.user_draft(a["id"], to="x@y.cn", subject="很多附件")
        for i in range(11):
            self.assertEqual(self.upload(d2["id"], "f%d.txt" % i, b"x%d" % i)[0], 200)
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d2["id"]})
        self.assertEqual(st, 400, r)
        self.assertIn("最多带 10 个附件", r["msg"])
        # 原信附件在 cloud-mail 上取不到：中文提示、一封不发
        n = len(CM["sent"])
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "legal@x.cn", "subject": "再转", "text": "x",
                                                        "forward_of": m["id"]})
        did3 = r["draft"]["id"]
        CM["atts"].pop("att/abc123.pdf")
        c, (st, r) = self.send(did3)
        self.assertIn(st, (400, 502), r)
        self.assertIn("原信附件「合同草案.pdf」取不到", r["msg"])
        self.assertEqual(len(CM["sent"]), n, "取不到附件就整封不发")
        self.assertEqual(drafts.get(did3)["status"], "failed")


# ============================================================== 回复 / 转发带原信附件（IMAP）
class OriginalAttTest(AttBase):
    def test_reply_and_forward_with_original_attachments(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        m, uid = self.mail_with_att()
        # 回复：默认不带
        sd = self.js("GET", "/api/mail/draft/seed?reply_to=" + m["id"])[1]["seed"]
        self.assertEqual([(x["name"], x["on"]) for x in sd["src_atts"]], [(CN_NAME, False)])
        idx = sd["src_atts"][0]["i"]
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": sd["to"], "subject": sd["subject"],
                                                        "text": "已盖章，见附件\n" + sd["text"], "reply_to": m["id"]})
        did = r["draft"]["id"]
        self.assertEqual(r["draft"]["atts"], [])
        # 勾上原信附件
        st, r = self.js("POST", "/api/mail/draft/save", {"id": did, "orig_atts": [idx]})
        self.assertEqual(st, 200, r)
        self.assertEqual([(x["name"], x["kind"]) for x in r["draft"]["atts"]], [(CN_NAME, "orig")])
        self.assertEqual([x["on"] for x in r["draft"]["src_atts"]], [True])
        self.assertNotIn("skey", json.dumps(r, ensure_ascii=False), "原信附件的来源键不给页面")
        self.assertEqual(self.js("POST", "/api/mail/draft/save", {"id": did, "orig_atts": [99]})[0], 400, "原信里没有的编号")
        c, (st, r) = self.send(did)
        self.assertEqual(st, 200, r)
        self.assertEqual(c["atts"][0]["kind"], "orig")
        msg, atts = self.atts_of(self.smtp_ssl.sent()[-1])
        self.assertEqual(atts, [(CN_NAME, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", XLSX)])
        self.assertTrue(msg["In-Reply-To"])
        self.assertEqual(msg["Subject"], "Re: 12 月合同")
        # 转发：Fwd: 主题、原信头部、默认带全部原信附件、没有 In-Reply-To
        sd = self.js("GET", "/api/mail/draft/seed?forward=" + m["id"])[1]["seed"]
        self.assertEqual(sd["subject"], "Fwd: 12 月合同")
        self.assertEqual(sd["to"], "")
        for k in ("---------- 转发的邮件 ----------", "发件人：张三 <zhangsan@example.com>", "主题：12 月合同", "日期：", "收件人：", "合同见附件"):
            self.assertIn(k, sd["text"])
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "legal@example.com", "subject": sd["subject"],
                                                        "text": "请审合同\n" + sd["text"], "forward_of": m["id"]})
        self.assertEqual(st, 200, r)
        self.assertTrue(r["draft"]["is_forward"])
        self.assertEqual([x["name"] for x in r["draft"]["atts"]], [CN_NAME])
        fid = r["draft"]["id"]
        self.assertEqual(self.upload(fid, "盖章页.jpg", b"\xff\xd8\xff\xe0jpeg")[0], 200)
        c, (st, r) = self.send(fid)
        self.assertEqual(st, 200, r)
        self.assertEqual([x["name"] for x in c["atts"]], [CN_NAME, "盖章页.jpg"])
        msg, atts = self.atts_of(self.smtp_ssl.sent()[-1])
        self.assertEqual([x[0] for x in atts], [CN_NAME, "盖章页.jpg"])
        self.assertEqual(atts[1][1], "image/jpeg")
        self.assertIsNone(msg["In-Reply-To"])
        self.assertEqual(msg["Subject"], "Fwd: 12 月合同")
        self.assertIn("---------- 转发的邮件 ----------", msg.get_body(("plain",)).get_content())
        # 「Fwd:」不重复加
        self.assertEqual(drafts.fwd_subject("Fwd: 12 月合同"), "Fwd: 12 月合同")
        self.assertEqual(drafts.fwd_subject("转发：报价"), "转发：报价")
        self.assertEqual(drafts.fwd_subject(""), "Fwd: （无主题）")

    def test_original_attachment_unavailable(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        m, uid = self.mail_with_att()
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "legal@example.com", "subject": "转",
                                                        "text": "x", "forward_of": m["id"]})
        did = r["draft"]["id"]
        # 服务器上那封被删了：缓存里还有，但附件取不到
        del SERVERS["imap.qq.com"]["12345@qq.com"]["msgs"][uid]
        c, (st, r) = self.send(did)
        self.assertIn(st, (400, 502), r)
        self.assertIn("原信附件「%s」取不到" % CN_NAME, r["msg"])
        self.assertIn("去掉这个附件", r["msg"])
        self.assertEqual(self.smtp_ssl.sessions, [], "取不到附件就不连发信服务器、一封不发")
        d = drafts.get(did)
        self.assertEqual(d["status"], "failed")
        self.assertIn("取不到", d["error"])
        # 去掉那个附件就能发
        st, r = self.js("POST", "/api/mail/draft/save", {"id": did, "orig_atts": []})
        self.assertEqual(st, 200, r)
        self.assertEqual(r["draft"]["status"], "draft")
        c, (st, r) = self.send(did)
        self.assertEqual(st, 200, r)
        # 原信所在账号被删了
        m2, _ = self.mail_with_att(subject="另一封")
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": "x@y.cn", "subject": "转 2", "text": "x",
                                                        "forward_of": m2["id"]})
        did2 = r["draft"]["id"]
        with drafts._Tx() as rows:     # 模拟原信账号已删（草稿里记着旧账号 id）
            for x in rows:
                if x["id"] == did2:
                    for at in x["atts"]:
                        at["account"] = "a00000000"
        n = len(self.smtp_ssl.sessions)
        c, (st, r) = self.send(did2)
        self.assertIn("原信所在的邮箱账号已经删除", r["msg"])
        self.assertEqual(len(self.smtp_ssl.sessions), n)


# ============================================================== 上限、路径穿越、鉴权
class LimitsTest(AttBase):
    def test_limits_traversal_and_auth(self):
        a = self.qq()
        d = self.user_draft(a["id"])
        did = d["id"]
        # 文件名净化 / 防目录穿越：只取最后一段，磁盘上只用随机 id
        for raw_name, want in (("../../etc/passwd", "passwd"), ("..\\..\\windows\\win.ini", "win.ini"),
                               ("/tmp/x/../../报价.pdf", "报价.pdf"), ("\u202egnp.exe", "gnp.exe"), ("con", "_con"),
                               ("a<b>:c|d?.txt", "a_b__c_d_.txt"), ("..", "附件")):
            st, r = self.upload(did, raw_name, b"data")
            self.assertEqual(st, 200, (raw_name, r))
            self.assertEqual(r["att"]["name"], want, raw_name)
        root = os.path.realpath(attach.att_dir())
        for n in self.att_files():
            self.assertTrue(os.path.realpath(os.path.join(root, n)).startswith(root + os.sep))
        self.assertFalse(os.path.exists(os.path.join(T._WB_TEST_STATE, "data", "etc")))
        for bad in ("../x", "..", "g" * 32, "/etc/passwd", "0" * 31, "A" * 32, None):
            with self.assertRaises(attach.AttError):
                attach.file_path(bad)
        self.assertEqual(self.js("POST", "/api/mail/att/remove", {"draft": did, "att": "../../etc/passwd"})[0], 404)
        # 空文件、缺名字、草稿不在
        self.assertEqual(self.upload(did, "空.txt", b"")[0], 400)
        self.assertEqual(self.upload(did, "", b"abc")[0], 400)
        self.assertEqual(self.upload("d000000000000", "x.txt", b"abc")[0], 404)
        self.assertEqual(self.upload("../../x", "x.txt", b"abc")[0], 404)
        # 超过单个上限：读请求体之前就 413（只发了头）
        st, r = self.raw_post("/api/mail/att/upload?draft=%s&name=big.zip" % did, attach.ONE_MAX + 1)
        self.assertEqual(st, 413, r)
        self.assertIn("单个附件最多", r["msg"])
        with patch.object(attach, "N_MAX", len(drafts.get(did)["atts"])):
            st, r = self.upload(did, "多一个.txt", b"x")
            self.assertEqual(st, 400)
            self.assertIn("附件太多", r["msg"])
        with patch.object(attach, "ENC_MAX", 3000), patch.object(attach, "ONE_MAX", 100000):
            st, r = self.upload(did, "合计超.bin", b"z" * 4000)
            self.assertEqual(st, 413)
            self.assertIn("附件合计太大", r["msg"])
        n_files = len(self.att_files())
        self.assertEqual(len(drafts.get(did)["atts"]), n_files, "被拒的没留下文件")
        self.assertEqual(os.listdir(os.path.join(attach.att_dir(), "tmp")), [], "没有上传残留")
        # 编码后合计：原始约 19MB 就到 25MB 上限
        self.assertLessEqual(attach.enc_size(attach.raw_cap()), attach.ENC_MAX)
        self.assertGreater(attach.enc_size(attach.raw_cap() + 512 * 1024), attach.ENC_MAX)
        # 鉴权：未登录 401、缺 X-WB 403、跨站 403
        path = "/api/mail/att/upload?draft=%s&name=x.txt" % did
        self.assertEqual(self.req("POST", path, b"abc", auth=False)[0], 401)
        self.assertEqual(self.req("POST", path, b"abc", xwb=False)[0], 403)
        self.assertEqual(self.req("POST", path, b"abc", headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.req("POST", path, b"abc", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        for p in ("/api/mail/att/remove", "/api/mail/att/from_files"):
            self.assertEqual(self.req("POST", p, {}, auth=False)[0], 401, p)
            self.assertEqual(self.req("POST", p, {}, xwb=False)[0], 403, p)
            self.assertEqual(self.req("POST", p, {}, headers={"Origin": "https://evil.example"})[0], 403, p)
            self.assertEqual(self.req("POST", p, b"x" * (70 * 1024), headers={"Content-Type": "application/json"})[0], 413, p)
        self.assertEqual(self.req("GET", "/api/mail/att/files", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/mail/att/files", xwb=False)[0], 403)
        self.assertEqual(len(self.att_files()), n_files, "被拒的请求一个文件都没写")
        # 已发送的不能再加附件
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        self.assertEqual(self.send(did)[1][0], 200)
        st, r = self.upload(did, "晚了.txt", b"x")
        self.assertEqual(st, 409)

    def test_confirm_invalidated_by_attachment_change(self):
        a = self.qq()
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        m, _ = self.mail_with_att()
        d = self.user_draft(a["id"])
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})
        tok = r["confirm"]["token"]
        self.assertEqual(self.upload(d["id"], "后加的.pdf", PDF)[0], 200)   # 确认之后又加了附件
        st, r = self.js("POST", "/api/mail/draft/send", {"id": d["id"], "confirm": tok})
        self.assertEqual(st, 409, r)
        self.assertIn("改过", r["msg"])
        self.assertEqual(self.smtp_ssl.sessions, [])
        # 确认之后去掉附件也作废
        att_id = drafts.get(d["id"])["atts"][0]["id"]
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": d["id"]})
        tok = r["confirm"]["token"]
        self.assertEqual([x["name"] for x in r["confirm"]["atts"]], ["后加的.pdf"])
        st, r = self.js("POST", "/api/mail/att/remove", {"draft": d["id"], "att": att_id})
        self.assertEqual(st, 200, r)
        self.assertEqual(self.att_files(), [], "去掉的附件文件马上删")
        self.assertEqual(self.js("POST", "/api/mail/draft/send", {"id": d["id"], "confirm": tok})[0], 409)
        # 回复草稿：确认后勾上原信附件也作废
        sd = self.js("GET", "/api/mail/draft/seed?reply_to=" + m["id"])[1]["seed"]
        st, r = self.js("POST", "/api/mail/draft/save", {"account": a["id"], "to": sd["to"], "subject": sd["subject"],
                                                        "text": "收到", "reply_to": m["id"]})
        rid = r["draft"]["id"]
        st, r = self.js("POST", "/api/mail/draft/prepare", {"id": rid})
        tok = r["confirm"]["token"]
        self.js("POST", "/api/mail/draft/save", {"id": rid, "orig_atts": [sd["src_atts"][0]["i"]]})
        self.assertEqual(self.js("POST", "/api/mail/draft/send", {"id": rid, "confirm": tok})[0], 409)
        self.assertEqual(self.smtp_ssl.sessions, [], "一封都没发")
        # 重新确认后照常发（确认框里有原信附件）
        c, (st, r) = self.send(rid)
        self.assertEqual(st, 200, r)
        self.assertEqual(c["att_orig"], 1)


# ============================================================== 清理
class CleanupTest(AttBase):
    def test_delete_send_failure_and_orphan_sweep(self):
        a = self.qq()
        d = self.user_draft(a["id"])
        self.upload(d["id"], "a.txt", b"aaa")
        self.upload(d["id"], "b.txt", b"bbb")
        self.assertEqual(len(self.att_files()), 2)
        # 删草稿：附件文件跟着删
        self.assertEqual(self.js("POST", "/api/mail/draft/delete", {"id": d["id"]})[0], 200)
        self.assertEqual(self.att_files(), [])
        # 发送失败：附件留着（改了能重发）
        d2 = self.user_draft(a["id"])
        self.upload(d2["id"], "c.txt", b"ccc")
        self.smtp_ssl.users["12345@qq.com"] = "wrong"
        c, (st, r) = self.send(d2["id"])
        self.assertEqual(st, 400, r)
        self.assertEqual(len(self.att_files()), 1)
        # 孤儿：没被引用、超过 24 小时的删；新的、被引用的留
        keep = self.att_files()[0]
        old_orphan, new_orphan = attach.new_file_id(), attach.new_file_id()
        for fid in (old_orphan, new_orphan):
            with open(attach.file_path(fid), "wb") as f:
                f.write(b"orphan")
        tmp_old = os.path.join(attach.att_dir(), "tmp", attach.new_file_id() + ".part")
        with open(tmp_old, "wb") as f:
            f.write(b"half")
        past = time.time() - 25 * 3600
        for p in (attach.file_path(old_orphan), attach.file_path(keep), tmp_old):
            os.utime(p, (past, past))
        with open(os.path.join(attach.att_dir(), "not-an-id.txt"), "wb") as f:
            f.write(b"x")
        os.utime(os.path.join(attach.att_dir(), "not-an-id.txt"), (past, past))
        draftweb.sweep_tick({})
        left = set(self.att_files())
        self.assertNotIn(old_orphan, left)
        self.assertIn(new_orphan, left, "24 小时内的不删（可能正挂到草稿上）")
        self.assertIn(keep, left, "被草稿引用的不删，再旧也不删")
        self.assertIn("not-an-id.txt", left, "不认识的文件不碰")
        self.assertFalse(os.path.exists(tmp_old))
        # 节流：10 分钟内不重复扫
        os.utime(attach.file_path(new_orphan), (past, past))
        self.assertTrue(attach.sweep(drafts.referenced_files()).get("skipped"))
        self.assertIn(new_orphan, self.att_files())
        r = attach.sweep(drafts.referenced_files(), force=True)
        self.assertEqual(r["files"], 1)
        # tick 已登记
        from wbcore.plugins import packs as _ext
        self.assertIn(draftweb.sweep_tick, [x["fn"] for x in _ext.items("tick")])


# ============================================================== Agent：原信附件、转发、快传文件（只认交给它的）、不收本地路径
class AgentAttTest(AttBase):
    def test_agent_orig_atts_forward_and_files(self):
        a = self.qq()
        m, _ = self.mail_with_att()
        # 2026-12-02 二期：不用再授权「所有 Agent → mail.draft_save」（草稿能撤销，总开关开着时直接存）
        res = handoff_mod.handoff("mail", self.aid, "转给法务", [{"type": "mail", "id": m["id"], "name": "x"}])
        self.assertTrue(res["ok"])
        self.assertIn("forward_of", chat_mod.chat_load(self.aid)[-1]["text"], "交给 Agent 的说明里教它转发")
        ag = "agent:" + self.aid
        # 回复带原信附件（编号来自 mail.get 的 attachments[].i）
        code, out = caps.call(ag, "mail.get", {"id": m["id"]})
        self.assertEqual(code, 200, out)
        ai = out["mail"]["attachments"][0]["i"]
        code, out = caps.call(ag, "mail.draft_save", {"reply_to": m["id"], "text": "收到", "orig_atts": [ai]})
        self.assertEqual(code, 200, out)
        self.assertEqual([x["name"] for x in out["draft"]["atts"]], [CN_NAME])
        self.assertEqual(caps.call(ag, "mail.draft_save", {"reply_to": m["id"], "text": "收到", "orig_atts": [ai + 7]})[0], 400)
        code, out = caps.call(ag, "mail.draft_save", {"reply_to": m["id"], "text": "收到", "orig_atts": True})
        self.assertEqual(code, 200, out)
        self.assertEqual([x["name"] for x in out["draft"]["atts"]], [CN_NAME])
        # 转发：默认全带，主题 Fwd:
        code, out = caps.call(ag, "mail.draft_save", {"forward_of": m["id"], "to": "legal@example.com", "text": "请审"})
        self.assertEqual(code, 200, out)
        self.assertEqual(out["draft"]["subject"], "Fwd: 12 月合同")
        self.assertEqual([x["src"] for x in out["draft"]["atts"]], ["orig"])
        fd = drafts.get(out["draft"]["id"])
        self.assertTrue(fd["text"].startswith("请审"))
        self.assertIn("---------- 转发的邮件 ----------", fd["text"])
        self.assertEqual(fd["fwd_of"], m["id"])
        # 不收本地路径 / 任意字段
        for bad in ({"reply_to": m["id"], "text": "x", "path": "/etc/passwd"},
                    {"reply_to": m["id"], "text": "x", "attachments": [{"path": "/etc/passwd"}]},
                    {"reply_to": m["id"], "text": "x", "files": ["/etc/passwd"]}):
            code, out = caps.call(ag, "mail.draft_save", bad)
            self.assertIn(code, (400, 403, 404), (bad, out))
        self.assertEqual(self.att_files(), [], "没有任何文件被读进来")
        # 没交给它的邮件不能挂原信附件（隐私闸门）
        m2, _ = self.mail_with_att(subject="别的合同")
        code, out = caps.call(ag, "mail.draft_save", {"forward_of": m2["id"], "to": "x@y.cn"})
        self.assertEqual(code, 403, out)
        # orig_atts 只能用在回复 / 转发上
        code, out = caps.call(ag, "mail.draft_save", {"to": "x@y.cn", "subject": "s", "text": "t", "orig_atts": True})
        self.assertEqual(code, 400, out)
        # 快传文件：快传没启用 -> 说清楚
        code, out = caps.call(ag, "mail.draft_save", {"to": "x@y.cn", "subject": "s", "text": "t", "files": ["0" * 32]})
        self.assertIn(code, (400, 404), out)
        st = {"mail": True, "files": True, "notes": False, "mindmap": False}
        with patch.object(ext, "_packs_state", return_value=st):
            ext._enabled_cache["map"] = None
            try:
                from packs.files import core as fcore
                mine = fcore.save_bytes(PDF, "交给你的报价.pdf", "user", "", "", None)
                other = fcore.save_bytes(b"secret", "工资表.xlsx", "user", "", "", None)
                fcore.grant(mine["id"], self.aid)
                code, out = caps.call(ag, "mail.draft_save", {"to": "x@y.cn", "subject": "报价", "text": "见附件", "files": [other["id"]]})
                self.assertEqual(code, 403, out)
                self.assertIn("没有交给你", out["msg"])
                n_drafts = len(drafts.all_drafts())
                code, out = caps.call(ag, "mail.draft_save", {"to": "x@y.cn", "subject": "报价", "text": "见附件", "files": [mine["id"]]})
                self.assertEqual(code, 200, out)
                self.assertEqual(out["draft"]["atts"], [{"name": "交给你的报价.pdf", "size": len(PDF), "src": "files"}])
                self.assertEqual(len(drafts.all_drafts()), n_drafts + 1)
                self.assertEqual(caps.call("agent:" + self.aid2, "mail.draft_save",
                                           {"to": "x@y.cn", "subject": "s", "text": "t", "files": [mine["id"]]})[0], 403, "别的 Agent 不行")
                code, out = caps.call("plugin:visit_log", "mail.draft_save", {"to": "x@y.cn", "subject": "s", "text": "t",
                                                                               "account": a["id"], "files": [mine["id"]]})
                self.assertEqual((code, out.get("error")), (403, "cross_write"), "插件不能调别人的写能力，更挂不了快传文件")
                # 用户从快传选
                d = self.user_draft(a["id"])
                st, r = self.js("GET", "/api/mail/att/files")
                self.assertTrue(r["enabled"])
                self.assertEqual({x["name"] for x in r["items"]}, {"交给你的报价.pdf", "工资表.xlsx"})
                st, r = self.js("POST", "/api/mail/att/from_files", {"draft": d["id"], "ids": [other["id"]]})
                self.assertEqual(st, 200, r)
                self.assertEqual([(x["name"], x["src"]) for x in r["draft"]["atts"]], [("工资表.xlsx", "files")])
                self.assertEqual(self.js("POST", "/api/mail/att/from_files", {"draft": d["id"], "ids": ["../../etc"]})[0], 404)
                # 快传那边删了，已复制的附件不受影响
                fcore.delete(other["id"])
                self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
                c, (st, r) = self.send(d["id"])
                self.assertEqual(st, 200, r)
                _, atts = self.atts_of(self.smtp_ssl.sent()[-1])
                self.assertEqual(atts[0][0], "工资表.xlsx")
                self.assertEqual(atts[0][2], b"secret")
            finally:
                ext._enabled_cache["map"] = None
        self.assertEqual(self.js("GET", "/api/mail/att/files")[1]["enabled"], False)


# ============================================================== 页面：版本号、截图（手机 / 桌面）
class PageTest(AttBase):
    def test_asset_version_and_elements(self):
        self.assertEqual(views.ASSET_VER, "20261203tc1")
        st, hd, raw = self.req("GET", "/?mode=mail&_wb_player_frame=1", xwb=False)
        html = raw.decode("utf-8")
        for k in ("wbmRdFwd", "wbmDfAtts", "wbmDfAdd", "wbmDfFiles", "wbmDfFile", "wbmFpMask", "/static/mail.js?v=20261203tc1",
                  "/static/mail.css?v=20261203tc1"):
            self.assertIn(k, html)

    @unittest.skipIf(sync_playwright is None, "没有 playwright")
    def test_screenshots_attach_forward_confirm(self):
        os.makedirs(SHOTS, exist_ok=True)
        self.qq(name="QQ 邮箱")
        self.smtp_ssl.users["12345@qq.com"] = "authcode-1"
        m, _ = self.mail_with_att(subject="12 月采购合同（盖章版）")
        up = os.path.join(TS.tempfile.mkdtemp(prefix="wb-up-"), "报价单 2026-12（含运费）.pdf")
        with open(up, "wb") as f:
            f.write(PDF * 200)
        st = {"mail": True, "files": True, "notes": False, "mindmap": False}
        exe = "/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None
        with patch.object(ext, "_packs_state", return_value=st):
            ext._enabled_cache["map"] = None
            from packs.files import core as fcore
            fcore.save_bytes(XLSX, "样品库存表 12-02.xlsx", "user", "", "", None)
            fcore.save_bytes(PDF, "营业执照扫描件.pdf", "user", "", "", None)
            try:
                with sync_playwright() as p:
                    br = p.chromium.launch(executable_path=exe, args=["--no-sandbox"]) if exe else p.chromium.launch(args=["--no-sandbox"])
                    for name, vp in (("desktop", {"width": 1366, "height": 860}), ("mobile", {"width": 390, "height": 844})):
                        ctx = br.new_context(viewport=vp, device_scale_factor=2 if name == "mobile" else 1)
                        ctx.add_cookies([{"name": "wb_sess", "value": self.token, "domain": "127.0.0.1", "path": "/"}])
                        pg = ctx.new_page()
                        errs = []
                        pg.on("pageerror", lambda e: errs.append(str(e)))
                        pg.goto("http://127.0.0.1:%d/?mode=mail&_wb_player_frame=1&id=%s" % (self.port, m["id"]))
                        pg.wait_for_selector("#wbmRdMask.open", timeout=10000)
                        pg.wait_for_selector(".wbm-attf", timeout=10000)
                        pg.wait_for_timeout(500)
                        self.assertTrue(pg.locator("#wbmRdFwd").is_visible())
                        pg.screenshot(path=os.path.join(SHOTS, "att-%s-read.png" % name))
                        # 转发 -> 草稿弹窗，原信附件默认勾上
                        pg.locator("#wbmRdFwd").click()
                        pg.wait_for_selector("#wbmDfMask.open", timeout=5000)
                        pg.wait_for_timeout(600)
                        self.assertEqual(pg.locator("#wbmDfTitle").inner_text(), "转发")
                        self.assertEqual(pg.locator("#wbmDfSubj").input_value(), "Fwd: 12 月采购合同（盖章版）")
                        self.assertTrue(pg.locator("#wbmDfOrig input[type=checkbox]").first.is_checked())
                        pg.locator("#wbmDfTo").fill("legal@example.com")
                        # 添加附件（上传）
                        pg.locator("#wbmDfFile").set_input_files(up)
                        pg.wait_for_selector(".wbm-df-a:not(.up)", timeout=10000)
                        self.assertIn("报价单 2026-12（含运费）.pdf", pg.locator("#wbmDfAList").inner_text())
                        pg.locator("#wbmDfAtts").scroll_into_view_if_needed()
                        pg.wait_for_timeout(300)
                        over = pg.evaluate("(function(){var d=document.querySelector('#wbmDfMask .wbm-dlg');"
                                           "return d.scrollWidth>d.clientWidth+1||d.getBoundingClientRect().right>innerWidth+1;})()")
                        self.assertFalse(over, "草稿弹窗不能横向溢出")
                        pg.screenshot(path=os.path.join(SHOTS, "att-%s-draft.png" % name))
                        # 从快传选
                        self.assertTrue(pg.locator("#wbmDfFiles").is_visible())
                        pg.locator("#wbmDfFiles").click()
                        pg.wait_for_selector("#wbmFpMask.open .wbm-fp-row", timeout=5000)
                        pg.wait_for_timeout(500)
                        pg.locator(".wbm-fp-row", has_text="样品库存表").locator("input").check()
                        over = pg.evaluate("(function(){var d=document.querySelector('#wbmFpMask .wbm-dlg');"
                                           "return d.scrollWidth>d.clientWidth+1||d.getBoundingClientRect().right>innerWidth+1;})()")
                        self.assertFalse(over, "快传弹窗不能横向溢出")
                        pg.screenshot(path=os.path.join(SHOTS, "att-%s-pick-files.png" % name))
                        pg.locator("#wbmFpOk").click()
                        pg.wait_for_function("!document.getElementById('wbmFpMask').classList.contains('open')", timeout=5000)
                        pg.wait_for_timeout(500)
                        self.assertIn("样品库存表 12-02.xlsx", pg.locator("#wbmDfAList").inner_text())
                        pg.screenshot(path=os.path.join(SHOTS, "att-%s-draft-files.png" % name))
                        # 发送 -> 确认框列出附件名和合计
                        pg.locator("#wbmDfSend").click()
                        pg.wait_for_selector("#wbmSdMask.open", timeout=5000)
                        pg.wait_for_timeout(600)
                        txt = pg.locator("#wbmSdBody").inner_text()
                        for k in ("附件 3 个", CN_NAME, "报价单 2026-12（含运费）.pdf", "样品库存表 12-02.xlsx", "合计", "原信"):
                            self.assertIn(k, txt)
                        self.assertEqual(self.smtp_ssl.sent(), [], "确认前没发")
                        over = pg.evaluate("(function(){var d=document.querySelector('#wbmSdMask .wbm-dlg');"
                                           "return d.scrollWidth>d.clientWidth+1||d.getBoundingClientRect().right>innerWidth+1;})()")
                        self.assertFalse(over, "确认框不能横向溢出")
                        pg.screenshot(path=os.path.join(SHOTS, "att-%s-confirm.png" % name))
                        if name == "mobile":
                            pg.locator("#wbmSdOk").click()
                            pg.wait_for_function("!document.getElementById('wbmSdMask').classList.contains('open')", timeout=10000)
                            pg.wait_for_timeout(300)
                            sent = self.smtp_ssl.sent()
                            self.assertEqual(len(sent), 1)
                            _, atts = self.atts_of(sent[0])
                            self.assertEqual([x[0] for x in atts], [CN_NAME, "报价单 2026-12（含运费）.pdf", "样品库存表 12-02.xlsx"])
                        self.assertEqual(errs, [], errs)
                        ctx.close()
                    br.close()
            finally:
                ext._enabled_cache["map"] = None


if __name__ == "__main__":
    unittest.main()
