"""邮箱回信草稿的接口和能力（2026-12-02）：先草稿、后确认发送。

设计约定：Agent 只能写草稿，用户确认后才发出。所以：
- Agent / 插件只有两个能力：mail.draft_save（write：建 / 改草稿；能撤销，Agent 直接调（总开关关着时弹窗问用户），
  别的插件调一律 403 cross_write（2026-12-02 二期）；每次调用由能力注册表记进 data/plugin_calls.log）和 mail.drafts（read：只列调用方自己建的）。
  **没有任何发送能力**，也没有给 Agent 令牌用的路由。
- 发送只有浏览器这一条路：POST /api/mail/draft/prepare（回发件账号、收件人、主题给确认弹窗 + 一次性确认码）
  -> 用户在弹窗里点「确认发送」-> POST /api/mail/draft/send {id, confirm}。两个都要登录会话（内核）、X-WB（内核）、
  同源（本包）、请求体 ≤64KB（内核）；确认码绑定发起它的会话、这条草稿和当时的版本号（草稿之后被改过就作废），10 分钟、只能用一次。
附件（2026-12-02 第二版，attach.py）：
- POST /api/mail/att/upload?draft=<草稿 id>&name=<文件名> 请求体是文件原始字节：内核 stream_post 挂载点（读请求体之前已查登录、
  X-WB、Origin），本包再查同源；读之前先核草稿状态、单个 / 数量 / 编码后合计上限、磁盘，不过就 413 / 400 并断开连接；
  通过了按 256KB 流式写进 data/mail/att/tmp/，收齐再原子挪进去、挂到草稿上（rev +1，旧确认码作废）。文件名净化后只当显示名。
- POST /api/mail/att/remove {draft, att}；POST /api/mail/att/from_files {draft, ids}（从快传复制，快传包要启用）；
  GET /api/mail/att/files?q=（快传里的文件，给「从快传选」弹窗）。
- 原信附件：草稿保存时给 orig_atts（原信附件的编号列表）；回复默认不带、转发默认全带。发送时现取，取不到整封不发（中文提示）。
- 转发：GET /api/mail/draft/seed?forward=<邮件 id>，保存时给 forward_of。
- 能力 mail.draft_save 多 forward_of、orig_atts（原信附件，要能读那封）、files（快传文件 id，只认用户交给这个 Agent 的文件）；
  不收任何本地路径（schema 里没有这种参数，传了 400）。
"""
import hashlib
import secrets as _secrets
import threading
import time

from urllib.parse import parse_qs

from packs.mail import attach, drafts, provider, sender, store
from packs.mail.sources import SourceError, ERROR_LABEL
from wbcore import util as _util

CAP_SAVE = "mail.draft_save"
CONFIRM_TTL = 600
CONFIRM_MAX = 50
_confirms = {}            # 确认码 -> {sess, id, rev, exp}
_c_lock = threading.Lock()
HANDOFF_NOTE = ("要回信时：调能力 mail.draft_save {\"reply_to\": \"<邮件 id>\", \"text\": \"回信正文（纯文本，不用写引用，工作台会自动加 Re: 主题、"
                "收件人和原信引用）\"} 存成草稿（用户能在首页撤销；返回 202 时是在等用户在弹窗里确认，"
                "等结果回到会话再说）。要带上原信附件加 \"orig_atts\": true；要转发给别人用 "
                "{\"forward_of\": \"<邮件 id>\", \"to\": \"…\", \"text\": \"附言\"}（默认带全部原信附件）。"
                "你不能发信：草稿存好后告诉用户到邮箱「草稿」里检查、点「发送」确认。")


def _P():
    from packs.mail import pack
    return pack


# ---------------------------------------------------------------- 对外形状
def public(d, amap=None, full=True):
    amap = amap if amap is not None else {a["id"]: a for a in store.accounts()}
    a = amap.get(d.get("account")) or {}
    out = {"id": d["id"], "account": d.get("account") or "", "account_name": a.get("name") or "",
           "account_user": a.get("user") or "", "color": a.get("color") or "#94a3b8",
           "provider": provider.of(a) if a else "",
           "to": drafts.fmt_rcpts(d.get("to")), "cc": drafts.fmt_rcpts(d.get("cc")),
           "to_list": d.get("to") or [], "cc_list": d.get("cc") or [],
           "subject": d.get("subject") or "", "reply_to": d.get("reply_to") or "",
           "reply_subject": d.get("reply_subject") or "", "is_reply": bool(d.get("reply_to") or d.get("in_reply_to")),
           "source": d.get("source") or "user", "by": d.get("by") or "", "by_name": d.get("by_name") or "",
           "user_edited": bool(d.get("user_edited")), "status": d.get("status") or "draft", "error": d.get("error") or "",
           "created": int(d.get("created") or 0), "updated": int(d.get("updated") or 0), "sent_at": int(d.get("sent_at") or 0),
           "rev": int(d.get("rev") or 1), "chars": len(d.get("text") or ""),
           "snippet": " ".join((d.get("text") or "").split())[:120],
           "fwd_of": d.get("fwd_of") or "", "fwd_subject": d.get("fwd_subject") or "", "is_forward": bool(d.get("fwd_of")),
           "atts": attach.public(d.get("atts")), "att_n": len(d.get("atts") or []),
           "att_size": sum(int(a.get("size") or 0) for a in d.get("atts") or []),
           "att_enc": attach.total_enc(d.get("atts"), d.get("text"))}
    out["send_from"] = d.get("send_from") or ""
    out["from"], out["from_note"] = from_info(d, a)
    if a:
        info = sender.describe(a)
        out["can_send"], out["send_via"], out["send_note"] = info["can_send"], info["label"], info["note"]
    else:
        out["can_send"], out["send_via"], out["send_note"] = False, "", "还没选发件账号（原来的账号已删除）"
    if full:
        out["text"] = d.get("text") or ""
        m = _src_msg(d)
        on = {a.get("idx") for a in d.get("atts") or [] if a.get("kind") == "orig"}
        out["src_atts"] = [dict(x, on=x["i"] in on) for x in _src_atts(m)] if m else []
        out["src_gone"] = bool((d.get("reply_to") or d.get("fwd_of")) and not m)
    return out


def from_info(d, a):
    """实际发件地址 + 提示（2026-12-03）。cloud-mail 的回信 / 转发默认用原邮件的收件地址发；cloud-mail 只允许用登录用户
    自己名下的地址发信（上次同步记下的 cm_own），不在名下就用账号地址，并说明原因。别的账号就是账号地址。"""
    a = a or {}
    base = str(a.get("user") or "")
    if a.get("kind") != "cloudmail":
        return base, ""
    own = [x for x in (store.get_state(a["id"]).get("cm_own") or []) if isinstance(x, str)]
    dflt = (a.get("cm_address") or "").lower()
    if not dflt or (own and dflt not in own):
        dflt = base.lower() if (not own or base.lower() in own) else own[0]
    want = str(d.get("send_from") or "").lower()
    if not want or want == dflt:
        return dflt, ""
    if want in own:
        return want, ""
    if not own:
        return dflt, "原邮件发给 %s；还没同步过，不知道它在不在这个 cloud-mail 用户名下。发送时会核对：在就用它发，不在就用 %s 发" % (want, dflt)
    return dflt, ("原邮件发给 %s，但这个地址不在登录用户名下（cloud-mail 只允许用自己名下的地址发信），所以用 %s 发出"
                  % (want, dflt))


def _src_msg(d):
    """回复 / 转发的那封原信（缓存里的）；没有或被清理了返回 None。"""
    mid = d.get("fwd_of") or d.get("reply_to") or ""
    return store.get_msg(mid) if mid else None


def _src_atts(m):
    return [{"i": a.get("idx"), "name": a.get("name") or "附件", "size": int(a.get("size") or 0)}
            for a in (m.get("atts") or []) if not a.get("inline")]


def _orig_patch(d, m, idxs):
    """草稿的附件 = 现有的上传 / 快传文件 + 原信附件里选中的 idxs（已经在的保留原条目，id 不变）。"""
    keep_files = [a for a in d.get("atts") or [] if a.get("kind") != "orig"]
    have = {a.get("idx"): a for a in d.get("atts") or [] if a.get("kind") == "orig"}
    want = []
    for i in idxs:
        if i in have:
            want.append(have[i])
        else:
            want += attach.orig_entries(m, [i])
    return keep_files + want


def _idx_list(v, m):
    """orig_atts 参数 -> idx 列表：true = 全部，false / 空 = 不带，列表 = 这些。"""
    if v is True:
        return [x["i"] for x in _src_atts(m)]
    if v in (False, None, "", []):
        return []
    if not isinstance(v, list) or len(v) > attach.N_MAX:
        raise attach.AttError(400, "orig_atts 要是 true / false 或原信附件编号的列表（最多 %d 个）" % attach.N_MAX)
    out = []
    for x in v:
        if isinstance(x, str) and x.strip().isdigit():
            x = int(x.strip())
        if isinstance(x, bool) or not isinstance(x, int):
            raise attach.AttError(400, "orig_atts 里要是附件编号（整数）")
        if x not in out:
            out.append(x)
    return out


def _who_name(ctx):
    if getattr(ctx, "agent", ""):
        try:
            from wbcore import chat as chat_mod
            return chat_mod.agent_name(ctx.agent)[:40]
        except Exception:
            return ctx.agent[:40]
    c = str(getattr(ctx, "caller", "") or "")
    if c.startswith(("pack:", "plugin:")):
        try:
            from wbcore.plugins import capabilities as _caps
            return _caps.provider_name(c[5:] if c.startswith("pack:") else c)[:40]
        except Exception:
            return c[:40]
    return ""


def _draft_err(h, e):
    h.send_json({"ok": False, "msg": e.msg}, e.code)


def _ensured(mid):
    """原信（lazy 的去服务器补正文，这样附件列表才全）。"""
    m = store.get_msg(mid)
    if m and m.get("body_state") == "lazy":
        m, _ = _P()._ensure_body(m, store.account(m["account"]))
    return m


def _fields_from(p, partial):
    """浏览器 / 能力提交的内容字段 -> 清洗过的 patch。partial=True 时没给的字段不出现。"""
    out = {}
    if "to" in p or not partial:
        out["to"] = drafts.clean_rcpts(p.get("to"), "收件人")
    if "cc" in p or not partial:
        out["cc"] = drafts.clean_rcpts(p.get("cc"), "抄送")
    if "subject" in p or not partial:
        out["subject"] = drafts.clean_subject(p.get("subject"))
    if "text" in p or not partial:
        out["text"] = drafts.clean_text(p.get("text"), drafts.TEXT_MAX)
    return out


def _account_id(v):
    """浏览器提交的 account：空 = 不选；要是已有的账号 id。"""
    v = str(v or "").strip()
    if not v:
        return ""
    if not store.account(v):
        raise drafts.DraftError(400, "发件账号不在了，请重新选一个")
    return v


# ---------------------------------------------------------------- 浏览器接口（登录 + X-WB + 同源，内核 64KB）
def api_list(h, u, q):
    P = _P()
    if not P._xwb(h):
        return
    st = P._q1(q, "status")
    amap = {a["id"]: a for a in store.accounts()}
    rows = drafts.all_drafts()
    if st:
        if st not in drafts.STATUSES:
            h.send_json({"ok": False, "msg": "status 只能是 draft / sending / sent / failed"}, 400)
            return
        rows = [x for x in rows if x["status"] == st]
    rows.sort(key=lambda x: (0 if x["status"] in ("draft", "failed", "sending") else 1, -(x.get("updated") or 0)))
    h.send_json({"ok": True, "items": [public(x, amap, full=False) for x in rows], "counts": drafts.counts(),
                 "limit": drafts.DRAFTS_MAX, "text_max": drafts.TEXT_MAX, "att": _att_limits()})


def _att_limits():
    from wbcore.plugins import packs as _ext
    return dict(attach.limits(), files_on=bool(_ext.enabled("files")))


def api_get(h, u, q):
    P = _P()
    if not P._xwb(h):
        return
    d = drafts.get(P._q1(q, "id"))
    if not d:
        h.send_json({"ok": False, "msg": "草稿不在了（可能已被删除）"}, 404)
        return
    h.send_json({"ok": True, "draft": public(d)})


def api_seed(h, u, q):
    """回复 / 转发的预填，不写盘：页面「回复」「转发」打开编辑弹窗用（用户点保存 / 发送 / 加附件才建草稿）。"""
    P = _P()
    if not P._xwb(h):
        return
    fwd = P._q1(q, "forward")
    m = _ensured(fwd or P._q1(q, "reply_to"))
    if not m:
        h.send_json({"ok": False, "msg": "原邮件不在了（可能已被删除或清理）"}, 404)
        return
    src = _src_atts(m)
    if fwd:
        sd = drafts.forward_seed(m, P._bj(m["date"]))
        seed = {"account": sd["account"], "to": "", "cc": "", "subject": sd["subject"], "text": "\n\n" + sd["body"],
                "fwd_of": m["id"], "fwd_subject": sd["fwd_subject"], "is_forward": True, "is_reply": False,
                "src_atts": [dict(x, on=True) for x in src]}     # 转发默认带上全部原信附件
    else:
        sd = drafts.reply_seed(m, store.account(m["account"]), P._bj(m["date"]))
        seed = {"account": sd["account"], "to": drafts.fmt_rcpts(sd["to"]), "cc": "", "subject": sd["subject"],
                "text": "\n\n" + sd["quote"], "reply_to": m["id"], "reply_subject": sd["reply_subject"], "is_reply": True,
                "src_atts": [dict(x, on=False) for x in src]}    # 回复默认不带
    seed["send_from"] = sd.get("send_from") or ""
    a = store.account(seed["account"]) or {}
    seed["from"], seed["from_note"] = from_info(seed, a)
    seed.update({"account_name": a.get("name") or "", "source": "user", "status": "draft", "atts": [],
                 "can_send": sender.describe(a)["can_send"] if a else False, "send_note": sender.describe(a)["note"] if a else ""})
    h.send_json({"ok": True, "seed": seed, "att": _att_limits()})


def api_save(h, p):
    P = _P()
    if not P._post_ok(h):
        return
    did = str(p.get("id") or "")
    try:
        if did:
            patch = _fields_from(p, partial=True)
            if "account" in p:
                patch["account"] = _account_id(p.get("account"))
            if "orig_atts" in p:
                d0 = drafts.get(did)
                if not d0:
                    raise drafts.DraftError(404, "草稿不在了（可能已被删除）")
                m = _src_msg(d0)
                idxs = _idx_list(p.get("orig_atts"), m) if m else []
                if idxs and not m:
                    raise drafts.DraftError(404, "原邮件不在了（可能已被清理），带不了原信附件")
                if m:
                    patch["atts"] = _orig_patch(d0, m, idxs)
            d = drafts.update(did, patch, who="user")
        else:
            f = _fields_from(p, partial=False)
            f["account"] = _account_id(p.get("account"))
            rid, fid = str(p.get("reply_to") or ""), str(p.get("forward_of") or "")
            if rid and fid:
                raise drafts.DraftError(400, "一封草稿只能是回复或转发其中一种")
            if rid or fid:
                m = _ensured(rid or fid)
                if not m:
                    raise drafts.DraftError(404, "原邮件不在了（可能已被删除或清理），可以去掉「回复 / 转发」另写一封")
                if rid:
                    sd = drafts.reply_seed(m, store.account(m["account"]), P._bj(m["date"]))
                    for k in ("reply_to", "reply_key", "reply_subject", "in_reply_to", "references", "send_from"):
                        f[k] = sd[k]
                else:
                    sd = drafts.forward_seed(m, P._bj(m["date"]))
                    f["fwd_of"], f["fwd_subject"], f["send_from"] = sd["fwd_of"], sd["fwd_subject"], sd["send_from"]
                default = [] if rid else True
                f["atts"] = attach.orig_entries(m, _idx_list(p.get("orig_atts", default), m))
                attach.check_fit(f["atts"], text=f.get("text"))
            d = drafts.create(f, "user", "user")
    except drafts.DraftError as e:
        _draft_err(h, e)
        return
    except attach.AttError as e:
        h.send_json({"ok": False, "msg": e.msg}, e.code)
        return
    h.send_json({"ok": True, "draft": public(d), "counts": drafts.counts()})


def api_delete(h, p):
    P = _P()
    if not P._post_ok(h):
        return
    try:
        drafts.delete(str(p.get("id") or ""))
    except drafts.DraftError as e:
        _draft_err(h, e)
        return
    h.send_json({"ok": True, "counts": drafts.counts()})


def _sess(h):
    return hashlib.sha256(("wb-mail-send|" + (h.cookie("wb_sess") or "")).encode("utf-8")).hexdigest()


def api_prepare(h, p):
    """发送前确认：检查能不能发，回弹窗要列的信息 + 一次性确认码。不发信。"""
    P = _P()
    if not P._post_ok(h):
        return
    d = drafts.get(str(p.get("id") or ""))
    if not d:
        h.send_json({"ok": False, "msg": "草稿不在了（可能已被删除）"}, 404)
        return
    if d["status"] in ("sent", "sending"):
        h.send_json({"ok": False, "msg": "这封已经发出去了" if d["status"] == "sent" else "这封正在发送"}, 409)
        return
    a = store.account(d.get("account"))
    if not a:
        h.send_json({"ok": False, "msg": "还没选发件账号"}, 400)
        return
    info = sender.describe(a)
    if not info["can_send"]:
        h.send_json({"ok": False, "msg": info["note"] or "这类账号不支持发信"}, 400)
        return
    if not d.get("to"):
        h.send_json({"ok": False, "msg": "还没填收件人"}, 400)
        return
    atts = d.get("atts") or []
    try:
        attach.check_fit(atts, text=d.get("text"))
    except attach.AttError as e:
        h.send_json({"ok": False, "msg": e.msg}, e.code)
        return
    if a.get("kind") == "cloudmail" and len(atts) > attach.CM_N_MAX:
        h.send_json({"ok": False, "msg": "cloud-mail 一封最多带 %d 个附件（它自己的限制），现在有 %d 个：去掉一些再发"
                     % (attach.CM_N_MAX, len(atts))}, 400)
        return
    tok = _secrets.token_urlsafe(24)
    now = time.time()
    with _c_lock:
        for k in [k for k, v in _confirms.items() if v["exp"] < now]:
            _confirms.pop(k, None)
        while len(_confirms) >= CONFIRM_MAX:
            _confirms.pop(min(_confirms, key=lambda k: _confirms[k]["exp"]), None)
        _confirms[tok] = {"sess": _sess(h), "id": d["id"], "rev": int(d.get("rev") or 1), "exp": now + CONFIRM_TTL}
    text = d.get("text") or ""
    h.send_json({"ok": True, "confirm": {
        "token": tok, "id": d["id"], "rev": int(d.get("rev") or 1), "ttl": CONFIRM_TTL,
        "from": from_info(d, a)[0] or a.get("user") or "", "from_note": from_info(d, a)[1],
        "account_name": a.get("name") or "", "color": a.get("color") or "#94a3b8",
        "account": d.get("account") or "", "provider": provider.of(a) if a else "",
        "via": info["label"], "to": drafts.fmt_rcpts(d.get("to")), "cc": drafts.fmt_rcpts(d.get("cc")),
        "n_rcpt": len(d.get("to") or []) + len(d.get("cc") or []), "subject": d.get("subject") or "（无主题）",
        "head": text[:200], "chars": len(text), "is_reply": bool(d.get("reply_to") or d.get("in_reply_to")),
        "reply_subject": d.get("reply_subject") or "", "source": d.get("source") or "user", "by_name": d.get("by_name") or "",
        "is_forward": bool(d.get("fwd_of")), "fwd_subject": d.get("fwd_subject") or "",
        "atts": attach.public(atts), "att_size": sum(int(x.get("size") or 0) for x in atts),
        "att_enc": attach.total_enc(atts, text), "att_orig": sum(1 for x in atts if x.get("kind") == "orig")}})


def api_send(h, p):
    """真正发出。只认 api_prepare 发的确认码（同一个会话、同一条草稿、同一版本、10 分钟内、一次）。"""
    P = _P()
    if not P._post_ok(h):
        return
    did = str(p.get("id") or "")
    tok = p.get("confirm")
    with _c_lock:
        c = _confirms.pop(tok, None) if isinstance(tok, str) and tok else None
    if not c or c["id"] != did or c["exp"] < time.time() or c["sess"] != _sess(h):
        h.send_json({"ok": False, "msg": "发送确认已失效：请重新点「发送」，在确认框里核对后再发", "code": "need_confirm"}, 409)
        return
    try:
        d = drafts.begin_send(did, c["rev"])
    except drafts.DraftError as e:
        _draft_err(h, e)
        return
    a = store.account(d.get("account"))
    if not a:
        d = drafts.finish_send(did, False, "发件账号不在了")
        h.send_json({"ok": False, "msg": "发件账号不在了", "draft": public(d)}, 400)
        return
    try:
        out = sender.send(a, store.get_secret(a["id"]), d)
    except SourceError as e:
        d = drafts.finish_send(did, False, e.msg)
        print("[mail] 草稿 %s 发送失败（%s）：%s" % (did, e.kind, e.msg), flush=True)
        code = 502 if e.kind in ("network", "timeout", "protocol") else 400
        h.send_json({"ok": False, "msg": e.msg, "kind": e.kind, "label": ERROR_LABEL.get(e.kind, ""),
                     "draft": public(d) if d else None}, code)
        return
    except Exception as e:   # 兜底：不让草稿卡在「发送中」
        d = drafts.finish_send(did, False, "发送出错（%s），不确定有没有发出：请到「已发送」核对" % type(e).__name__)
        print("[mail] 草稿 %s 发送出错：%r" % (did, e), flush=True)
        h.send_json({"ok": False, "msg": d["error"] if d else "发送出错", "draft": public(d) if d else None}, 500)
        return
    sent_atts = d.get("atts") or []
    d = drafts.finish_send(did, True, message_id=out.get("message_id") or "")
    attach.remove_files(sent_atts)   # 发出去了：上传的附件文件马上删（记录里只留名字和大小）
    msg = "已发出" + ("（%d 个收件人被拒：%s）" % (len(out["refused"]), "、".join(out["refused"][:3])) if out.get("refused") else "")
    info = out.get("info") if isinstance(out.get("info"), dict) else {}
    if info.get("from"):
        msg += "（发件地址 %s%s）" % (info["from"], "；原收件地址 %s 不在登录用户名下，cloud-mail 不允许用它发" % info["from_wanted"]
                                       if info.get("from_fallback") else "")
    h.send_json({"ok": True, "msg": msg, "draft": public(d) if d else None, "refused": out.get("refused") or [],
                 "sent_copy": out.get("sent_copy") or "", "counts": drafts.counts()})


# ---------------------------------------------------------------- 附件（浏览器）
def _editable(did):
    d = drafts.get(did)
    if not d:
        raise drafts.DraftError(404, "草稿不在了（可能已被删除）：先保存草稿再加附件")
    if d["status"] in ("sending", "sent"):
        raise drafts.DraftError(409, "这封已经%s，不能再改附件" % ("在发送" if d["status"] == "sending" else "发出去了"))
    return d


def api_att_upload(h, u, length, aid):
    """stream_post：内核已查登录、X-WB、Origin；这里再查 Sec-Fetch-Site，读请求体之前把能查的都查完。"""
    def bail(code, msg, consumed=False):
        if not consumed:
            h.close_connection = True   # 没读请求体就回复：断开，别让剩下的字节被当成下一个请求
        h.send_json({"ok": False, "msg": msg}, code)
    if not _util.same_origin(h.headers):
        return bail(403, "forbidden")
    q = parse_qs(u.query)
    did = (q.get("draft") or [""])[0]
    raw_name = (q.get("name") or [""])[0]
    if not raw_name.strip():
        return bail(400, "缺文件名")
    name = attach.clean_name(raw_name)
    try:
        d = _editable(did)
        attach.precheck_upload(d.get("atts"), length, d.get("text"))
    except drafts.DraftError as e:
        return bail(e.code, e.msg)
    except attach.AttError as e:
        return bail(e.code, e.msg)
    try:
        fid = attach.receive(h.rfile, length)
    except attach.AttError as e:
        return bail(e.code, e.msg)   # 读了一半：也断开
    entry = attach.file_entry(fid, name, length, "upload")
    try:
        d = drafts.add_atts(did, [entry])
    except (drafts.DraftError, attach.AttError) as e:
        attach.remove_files([entry])
        return bail(e.code, e.msg, consumed=True)
    h.send_json({"ok": True, "att": attach.public([entry])[0], "draft": public(d), "counts": drafts.counts()})


def api_att_remove(h, p):
    P = _P()
    if not P._post_ok(h):
        return
    try:
        d = drafts.remove_att(str(p.get("draft") or ""), str(p.get("att") or ""))
    except drafts.DraftError as e:
        _draft_err(h, e)
        return
    h.send_json({"ok": True, "draft": public(d)})


def _files_core():
    from wbcore.plugins import packs as _ext
    if not _ext.enabled("files"):
        raise attach.AttError(400, "「文件快传」没有启用，不能从快传选文件")
    from packs.files import core as fcore
    return fcore


def api_att_files(h, u, q):
    """「从快传选」弹窗：快传里的文件（名字、大小、时间），太大的标出来。"""
    P = _P()
    if not P._xwb(h):
        return
    try:
        fcore = _files_core()
    except attach.AttError as e:
        h.send_json({"ok": True, "enabled": False, "items": [], "msg": e.msg})
        return
    kw = P._q1(q, "q").strip().lower()[:100]
    rows = sorted(fcore.all_meta(), key=lambda m: -int(m.get("created") or 0))
    items = []
    for m in rows:
        if kw and kw not in str(m.get("name") or "").lower():
            continue
        items.append({"id": m["id"], "name": m.get("name") or "", "size": int(m.get("size") or 0),
                      "created": int(m.get("created") or 0), "too_big": int(m.get("size") or 0) > attach.ONE_MAX})
        if len(items) >= 200:
            break
    h.send_json({"ok": True, "enabled": True, "items": items, "att": _att_limits()})


def _copy_files(did, ids, who="user", check=None):
    """从快传复制几个文件挂到草稿上。check(meta) 可再加权限判断（Agent 用）。"""
    if not isinstance(ids, list) or not ids or len(ids) > attach.N_MAX:
        raise attach.AttError(400, "要选哪些快传文件？（一次 1–%d 个）" % attach.N_MAX)
    fcore = _files_core()
    d = _editable(did)
    metas = []
    for fid in ids:
        m = fcore.get(str(fid))
        if not m:
            raise attach.AttError(404, "快传里没有这个文件了（可能已过期或被删除）")
        if check:
            check(m)
        metas.append(m)
    cur = list(d.get("atts") or [])
    for m in metas:   # 先整体核一遍上限，免得复制了一半
        attach.check_fit(cur, int(m.get("size") or 0), 1, d.get("text"))
        cur.append({"size": int(m.get("size") or 0)})
    entries = []
    try:
        for m in metas:
            fid = attach.copy_from(fcore.blob_path(m["id"]), int(m.get("size") or 0))
            entries.append(attach.file_entry(fid, m.get("name") or "附件", int(m.get("size") or 0), "files"))
        return drafts.add_atts(did, entries, who=who)
    except Exception:
        attach.remove_files(entries)
        raise


def api_att_from_files(h, p):
    P = _P()
    if not P._post_ok(h):
        return
    try:
        d = _copy_files(str(p.get("draft") or ""), p.get("ids"))
    except drafts.DraftError as e:
        _draft_err(h, e)
        return
    except attach.AttError as e:
        h.send_json({"ok": False, "msg": e.msg}, e.code)
        return
    h.send_json({"ok": True, "draft": public(d)})


def sweep_tick(state=None):
    """孤儿附件清理（tick 每 2 分钟调，attach.sweep 自己限每 10 分钟最多一次）。"""
    try:
        r = attach.sweep(drafts.referenced_files())
        if r.get("files") or r.get("tmp"):
            print("[mail] 清理了 %d 个孤儿附件、%d 个上传残留" % (r["files"], r["tmp"]), flush=True)
    except Exception as e:
        print("[mail] 附件清理出错：%s" % type(e).__name__, flush=True)


# ---------------------------------------------------------------- 能力（Agent / 插件：只能建 / 改草稿）
def _caller(ctx):
    """-> (by, source)：Agent 是 ("agent:<编号>", "agent")，插件 / 包 / 规则是 (调用方, "agent")，用户 / 内核是 ("user", "user")。"""
    agent = str(getattr(ctx, "agent", "") or "")
    caller = str(getattr(ctx, "caller", "") or "")
    if agent:
        return "agent:" + agent, "agent"
    if caller.startswith(("plugin:", "pack:", "rule:")):
        return caller[:80], "agent"
    return "user", "user"


def _agent_files_check(ctx):
    """Agent 引用快传文件：只认用户「交给」过这个 Agent 的文件（单聊是它自己，群里它是成员），插件一律不行。
    这样 Agent 没法借邮件附件把用户没给它看过的文件带出去；发送仍要用户在确认框里核对附件名。"""
    agent = str(getattr(ctx, "agent", "") or "")
    if not agent:
        raise PermissionError("只有 Agent 能引用快传文件，而且只能是用户交给它的文件；插件不能挂快传文件")
    P = _P()

    def check(m):
        from packs.files import core as fcore
        if not any(P._member(agent, c) for c in fcore.granted_convs(m["id"])):
            raise PermissionError("快传文件「%s」没有交给你：用户在文件快传里点「交给 Agent」选了你，你才能把它挂到草稿上"
                                  % str(m.get("name") or "")[:40])
    return check


def cap_save(args, ctx):
    """建（不给 id）或改（给 id，只能改自己建的、还没发的）一封草稿。永远不会发信。"""
    P = _P()
    who, src = _caller(ctx)
    amap = P._acct_map()
    try:
        did = str(args.get("id") or "")
        if did:
            if not drafts.ID_RE.match(did):
                raise ValueError("id 要是草稿 id（d 开头 13 位，用 mail.drafts 查）")
            patch = _fields_from(args, partial=True)
            if args.get("account"):
                patch["account"] = P._acct_arg(args, amap)
            if args.get("reply_to") or args.get("forward_of"):
                raise ValueError("改草稿时不能换回复 / 转发的邮件：要回复 / 转发另一封就新建一条")
            if args.get("orig_atts") is not None:
                d0 = drafts.get(did)
                if not d0:
                    return 404, {"ok": False, "msg": "草稿不在了"}
                if who != "user" and d0.get("by") != who:
                    raise PermissionError("只能改你自己建的草稿")
                mid = d0.get("fwd_of") or d0.get("reply_to")
                if not mid:
                    raise ValueError("orig_atts 只能用在回复 / 转发的草稿上")
                P._gate(ctx, CAP_SAVE, mid)
                m = store.get_msg(mid)
                if not m:
                    return 404, {"ok": False, "msg": "原邮件不在了（可能已被清理），带不了原信附件"}
                patch["atts"] = _orig_patch(d0, m, _idx_list(args.get("orig_atts"), m))
            before = {}
            d = drafts.update(did, patch, who=who, snap=before)
            if args.get("files"):
                d = _copy_files(did, args.get("files"), who=who, check=_agent_files_check(ctx))
            _journal_update(ctx, d, before, bool(args.get("files")))
        else:
            rid, fwd = str(args.get("reply_to") or ""), str(args.get("forward_of") or "")
            if rid and fwd:
                raise ValueError("reply_to 和 forward_of 只能给一个")
            text = drafts.clean_text(args.get("text"), drafts.TEXT_MAX)
            if not text.strip() and not fwd:
                raise ValueError("text 要有正文（回复时只写你的回信，引用会自动加）")
            f = {"cc": drafts.clean_rcpts(args.get("cc"), "抄送")}
            files_check = _agent_files_check(ctx) if args.get("files") else None   # 先查权限，没权限一条都不建
            if rid or fwd:
                mid = rid or fwd
                if not store.MSG_ID_RE.match(mid):
                    raise ValueError("%s 要是邮件 id（m 开头 24 位）" % ("reply_to" if rid else "forward_of"))
                P._gate(ctx, CAP_SAVE, mid)       # 回复 / 转发要能读原信（用户允许读邮件，或这封交给了你）
                m = _ensured(mid)
                if not m:
                    return 404, {"ok": False, "msg": "原邮件不在了"}
                if rid:
                    sd = drafts.reply_seed(m, store.account(m["account"]), P._bj(m["date"]))
                    f.update({k: sd[k] for k in ("account", "to", "subject", "reply_to", "reply_key", "reply_subject",
                                                   "in_reply_to", "references", "send_from")})
                    if args.get("quote", True) is not False:
                        text = (text.rstrip() + "\n\n" + sd["quote"])
                else:
                    sd = drafts.forward_seed(m, P._bj(m["date"]))
                    f.update({k: sd[k] for k in ("account", "to", "subject", "fwd_of", "fwd_subject", "send_from")})
                    text = (text.rstrip() + "\n\n" + sd["body"]).lstrip("\n")
                if len(text) > drafts.TEXT_MAX:
                    text = text[:drafts.TEXT_MAX]
                if args.get("to"):
                    f["to"] = drafts.clean_rcpts(args.get("to"), "收件人")
                if args.get("subject"):
                    f["subject"] = drafts.clean_subject(args.get("subject"))
                if args.get("account"):
                    f["account"] = P._acct_arg(args, amap)
                f["text"] = text
                ov = args.get("orig_atts")
                f["atts"] = attach.orig_entries(m, _idx_list(bool(fwd) if ov is None else ov, m))
                attach.check_fit(f["atts"], text=text)
            else:
                if args.get("orig_atts"):
                    raise ValueError("orig_atts 只能和 reply_to / forward_of 一起用")
                f["to"] = drafts.clean_rcpts(args.get("to"), "收件人")
                f["subject"] = drafts.clean_subject(args.get("subject"))
                f["text"] = text
                acct = P._acct_arg(args, amap) if args.get("account") else ""
                if not acct:
                    if len(amap) != 1:
                        raise ValueError("新写的信（不是回复）要指定 account：发件账号的 id、显示名或邮箱地址（用 mail.accounts 看）")
                    acct = next(iter(amap))
                f["account"] = acct
            if files_check:   # 快传文件：建之前先核存在、授权、上限
                fcore = _files_core()
                cur = list(f.get("atts") or [])
                for fid in args.get("files") or []:
                    fm = fcore.get(str(fid))
                    if not fm:
                        return 404, {"ok": False, "msg": "快传里没有这个文件了：%s" % str(fid)[:40]}
                    files_check(fm)
                    attach.check_fit(cur, int(fm.get("size") or 0), 1, text)
                    cur.append({"size": int(fm.get("size") or 0)})
            d = drafts.create(f, src, who, _who_name(ctx))
            if files_check:
                try:
                    d = _copy_files(d["id"], args.get("files"), who=who, check=files_check)
                except Exception:
                    drafts.delete(d["id"])
                    raise
            if src == "agent":
                _notify_new(d, amap)
            ctx.journal("mail_draft", d["id"], name=_draft_name(d), summary="起草邮件「%s」（还没发）" % _draft_name(d)[:40],
                        undo={"kind": "create", "id": d["id"], "rev": int(d["rev"])}, url="/?mode=mail&box=drafts&draft=" + d["id"],
                        reason="" if int(d["rev"]) <= (2 if files_check else 1) else "建好以后马上又被改过，没法确定撤到哪一版")
    except drafts.DraftError as e:
        if e.code == 403:
            raise PermissionError(e.msg)
        if e.code in (400, 413):
            raise ValueError(e.msg)
        return e.code, {"ok": False, "msg": e.msg}
    except attach.AttError as e:
        if e.code in (400, 413):
            raise ValueError(e.msg)
        return e.code, {"ok": False, "msg": e.msg}
    pd = public(d, amap)
    out = {k: pd[k] for k in ("id", "status", "account_name", "account_user", "to", "cc", "subject", "reply_subject",
                              "fwd_subject", "chars", "rev", "att_size")}
    out["atts"] = [{"name": a["name"], "size": a["size"], "src": a["src"]} for a in pd["atts"]]
    return {"ok": True, "draft": out, "url": "/?mode=mail&box=drafts&draft=" + d["id"],
            "note": "已存成草稿，没有发出。请告诉用户到邮箱「草稿」里检查后点「发送」确认；你不能发信。"}


def _draft_name(d):
    return (d.get("subject") or "").strip() or "（无主题）"


def _journal_update(ctx, d, before, with_files):
    """Agent 改了自己的草稿（2026-12-02 操作记录）：留底 = 改之前的内容字段；撤销 = 恢复它。
    这次去掉的附件文件已经删了（恢复不了）、或中间插进了别人的改动，就标「不能撤销」。"""
    if not before:
        return
    now_ids = {str(a.get("id")) for a in d.get("atts") or []}
    lost = [a for a in before.get("atts") or [] if a.get("kind") == "file" and str(a.get("id")) not in now_ids]
    steps = int(d.get("rev") or 0) - int(before.get("rev") or 0)
    reason = ("这次没有改动任何内容" if steps <= 0 else
              "Agent 这次去掉的附件文件已经删了，恢复不了" if lost else
              "改的同时还有别人在改，没法确定撤到哪一版" if steps > (2 if with_files else 1) else "")
    ctx.journal("mail_draft", d["id"], name=_draft_name(d), summary="改了草稿「%s」" % _draft_name(d)[:40],
                undo=None if reason else {"kind": "update", "id": d["id"], "rev": int(d["rev"])},
                snap=None if reason else before, url="/?mode=mail&box=drafts&draft=" + d["id"], reason=reason)


def undo_save(entry, ctx):
    """撤销 mail.draft_save：新建的删掉；改过的恢复成改之前（留底）。已发送 409，之后被改过 409，不在了 410。"""
    u = entry["undo"]
    try:
        if u.get("kind") == "update":
            d = drafts.undo_update(u["id"], u["rev"], entry.get("snap"))
            return {"ok": True, "msg": "草稿「%s」已恢复成 Agent 改之前的样子" % _draft_name(d)[:40]}
        d = drafts.undo_create(u["id"], u["rev"])
    except drafts.DraftError as e:
        return e.code, {"ok": False, "msg": e.msg}
    return {"ok": True, "msg": "已删掉 Agent 起草的「%s」" % _draft_name(d)[:40]}


def cap_list(args, ctx):
    """调用方自己建的草稿（Agent 看自己起草的；不含别人的、用户自己的）。"""
    who, _ = _caller(ctx)
    amap = {a["id"]: a for a in store.accounts()}
    rows = [x for x in drafts.all_drafts() if who == "user" or x.get("by") == who]
    rows.sort(key=lambda x: -(x.get("updated") or 0))
    lim = max(1, min(50, int(args.get("limit") or 20)))
    out = []
    for x in rows[:lim]:
        pd = public(x, amap, full=bool(args.get("text")))
        keep = ("id", "status", "error", "account_name", "to", "cc", "subject", "reply_subject", "fwd_subject", "chars", "updated",
                "user_edited")
        item = {k: pd[k] for k in keep}
        item["atts"] = [{"name": a["name"], "size": a["size"], "src": a["src"]} for a in pd["atts"]]
        if args.get("text"):
            item["text"] = pd["text"]
        item["url"] = "/?mode=mail&box=drafts&draft=" + x["id"]
        out.append(item)
    return {"ok": True, "drafts": out, "more": len(rows) > lim,
            "note": "status：draft 草稿 / sending 发送中 / sent 用户已确认发出 / failed 发送失败。发送只能由用户在邮箱页确认。"}


def _notify_new(d, amap):
    """Agent 起草了一封：工作台消息提醒用户去确认（会走手机推送）。失败不影响草稿。"""
    try:
        from wbcore.alerts import notify_post
        a = amap.get(d.get("account")) or {}
        notify_post("📝 %s 起草了一封邮件，等你确认：「%s」→ %s（发件：%s）。到邮箱「草稿」检查后点「发送」才会发出：/?mode=mail&box=drafts&draft=%s"
                    % (d.get("by_name") or "Agent", (d.get("subject") or "（无主题）")[:60], drafts.fmt_rcpts(d.get("to"))[:80] or "（没填收件人）",
                       a.get("name") or "未选账号", d["id"]), idempotency_key="mail-draft-" + d["id"])
    except Exception as e:
        print("[mail] 草稿提醒没发出：%s" % type(e).__name__, flush=True)


def register(r):
    r.get("/api/mail/drafts", api_list)
    r.get("/api/mail/draft", api_get)
    r.get("/api/mail/draft/seed", api_seed)
    r.post("/api/mail/draft/save", api_save)
    r.post("/api/mail/draft/delete", api_delete)
    r.post("/api/mail/draft/prepare", api_prepare)
    r.post("/api/mail/draft/send", api_send)
    r.stream_post("/api/mail/att/upload", api_att_upload)    # 附件上传：大请求体，内核读之前交给本包流式读
    r.post("/api/mail/att/remove", api_att_remove)
    r.post("/api/mail/att/from_files", api_att_from_files)
    r.get("/api/mail/att/files", api_att_files)
    r.tick(sweep_tick, order=70)
    S = lambda mx, desc="": {"type": "string", "max": mx, "desc": desc}   # noqa: E731
    rc = {"type": ["string", "array"], "max": drafts.RCPT_MAX * 340, "desc": "邮箱地址，逗号分隔或列表，可带名字：张三 <zhangsan@example.com>"}
    r.capability(CAP_SAVE, cap_save, mode="write", label="邮箱", timeout=15, undo=undo_save,
                 desc="建或改一封邮件草稿（只存草稿，不会发出；用户在邮箱页检查后自己点「发送」）。回复某封邮件给 reply_to + text"
                      "（自动填收件人、Re: 主题、原信引用），转发给 forward_of + to（可带 text 附言）；orig_atts 带原信附件，"
                      "files 挂用户交给你的快传文件；改自己建的草稿给 id + 要改的字段。用户能在首页撤销",
                 schema={"id": S(20, "要改的草稿 id（不给 = 新建）"),
                         "reply_to": S(32, "回复哪封邮件（邮件 id，m 开头）；要能读这封（交给你的，或用户允许读邮件）"),
                         "account": S(254, "发件账号 id、显示名或邮箱地址；回复时默认原信所在账号"),
                         "to": rc, "cc": dict(rc, desc="抄送，同收件人格式"),
                         "subject": S(drafts.SUBJECT_MAX, "主题；回复时默认「Re: 原主题」"),
                         "text": {"type": "string", "max": drafts.TEXT_MAX, "desc": "正文（纯文本）。回复时只写你的回信，引用会自动加在后面"},
                         "quote": {"type": "boolean", "desc": "回复时要不要在后面加原信引用，默认 true"},
                         "forward_of": S(32, "转发哪封邮件（邮件 id）：主题加 Fwd:、正文带原信头部和原文，默认带上全部原信附件；"
                                             "要能读这封。to 填转发给谁（可空，用户补）"),
                         "orig_atts": {"type": ["boolean", "array"], "max": attach.N_MAX,
                                       "desc": "带上原信附件：true 全部 / false 不带 / 原信附件编号列表（mail.get 返回的 attachments[].i）。"
                                               "回复默认不带，转发默认全带；发送时工作台去邮箱服务器取"},
                         "files": {"type": "array", "items": "string", "max": attach.N_MAX,
                                   "desc": "挂上文件快传里的文件（快传文件 id）：只能是用户「交给」你的文件。不能挂本地路径"}})
    r.capability("mail.drafts", cap_list, label="邮箱",
                 desc="列出你（调用方）自己建的邮件草稿和状态（draft / sent / failed）；sent 表示用户已确认发出",
                 schema={"limit": {"type": "integer", "min": 1, "max": 50, "desc": "最多几条，默认 20"},
                         "text": {"type": "boolean", "desc": "要不要带正文，默认不带"}})
