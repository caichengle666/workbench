"""邮箱（第一方包，2026-12-01）：多个邮箱账号（含多个 Gmail）统一收件箱，IMAP + 自建 cloud-mail，后台增量同步。

路由（全部只增；浏览器的要登录；JSON GET 和所有 POST 要 X-WB: 1；POST 再查 Origin / Sec-Fetch-Site 同源）：
  GET  /api/mail/list?account=&provider=&unread=1&q=&before=<date>:<id>&limit=   统一收件箱（摘要，不含正文）；
                                            provider=（2026-12-02）只看某种服务商的账号（gmail / qq / qq_ex / netease / outlook / cloudmail / other）
  GET  /api/mail/get?id=                    一封邮件：信头、纯文字正文、附件列表（正文没拉的此时去服务器取）
  GET  /api/mail/body?id=&img=1             清洗后的 HTML 正文，给沙箱 iframe（CSP sandbox，默认拦远程图）
  GET  /api/mail/att?id=&i=                 下载附件（一律 attachment + octet-stream 风险类型、nosniff、CSP sandbox）
  GET  /api/mail/accounts                   账号（不含密码，只给 has_secret）、预设、本包设置
  GET  /api/mail/status                     各账号同步状态 + 未读数（同步时页面轮询）
  POST /api/mail/account/save {…, password} 新建 / 修改（password 留空 = 不改）
  POST /api/mail/account/delete {id}        删除账号（连同它的缓存、同步游标、密钥）
  POST /api/mail/account/test {id? 或 账号字段 + password}   测试连接（不保存）
  POST /api/mail/sync {id?}                 立即同步（不给 id = 全部启用的账号）
  POST /api/mail/read {ids, read}           标已读 / 未读（本地；账号勾了「打开时在服务器标记已读」的再去服务器标）
  POST /api/mail/trash {id, confirm?}       删除（2026-12-03，packs/mail/trash.py）：IMAP = 移到服务器垃圾箱（能撤销）；
                                            cloud-mail 没有垃圾箱 = 永久删除，要 confirm: true（没给 409 need_confirm，页面先弹确认）
  POST /api/mail/untrash {id}               撤销删除：从垃圾箱移回收件箱（邮件 id 不变）；7 天内
  POST /api/mail/settings {agent_read, cache_mb, google_client_id?, google_client_secret?（空 = 不改）, google_clear?,
                           public_app_name?, public_contact?（公开页 /about /privacy /terms 的应用名和联系邮箱，空 = 清掉）}
  POST /api/mail/oauth/check {}             「检查配置」：逐项体检 Google 登录配置（地址、公开页、ID、密钥、Google 验证、登录），不回任何密钥
  POST /api/mail/oauth/start {account?, mode: popup|page}   「用 Google 登录」：返回 Google 授权地址（state + PKCE）
  GET  /api/mail/oauth/callback?code=&state=   Google 跳回来（顶层 GET，带登录 cookie；不要 X-WB，靠一次性 state + 会话绑定）：
                                            换令牌、新建 / 更新 Gmail 账号，回一个小页面 postMessage 给 opener 后关窗
回信草稿（2026-12-02，先草稿、后确认发送；packs/mail/drafts.py、sender.py）：
  GET  /api/mail/drafts?status=             草稿列表（不含正文）+ 计数（agent_pending = Agent 起草、还没发的）
  GET  /api/mail/draft?id=                  一条草稿（含正文）
  GET  /api/mail/draft/seed?reply_to=<邮件 id>   回复的预填（收件人、Re: 主题、引用、In-Reply-To），不写盘
  POST /api/mail/draft/save {id?, account, to, cc, subject, text, reply_to?}   用户新建 / 修改
  POST /api/mail/draft/delete {id}
  POST /api/mail/draft/prepare {id}         发送前确认：回发件账号、收件人、主题给弹窗 + 一次性确认码（绑定会话和这一版草稿，10 分钟）
  POST /api/mail/draft/send {id, confirm}   真正发出（只有这一个发送入口；Agent / 插件没有任何发送接口）
附件和转发（2026-12-02 第二版；packs/mail/attach.py）：
  GET  /api/mail/draft/seed?forward=<邮件 id>   转发的预填（Fwd: 主题、原信头部 + 原文、原信附件默认全选）
  POST /api/mail/draft/save 多 forward_of（新建转发）、orig_atts（原信附件编号列表；回复默认不带、转发默认全带）
  POST /api/mail/att/upload?draft=&name=    上传附件（请求体是文件原始字节，stream_post 流式读；单个 / 数量 / 编码后合计有上限）
  POST /api/mail/att/remove {draft, att}    去掉一个附件
  POST /api/mail/att/from_files {draft, ids}   从文件快传复制几个文件挂上（快传包要启用）
  GET  /api/mail/att/files?q=               「从快传选」弹窗的文件列表
能力：mail.accounts / mail.list / mail.search / mail.get（read；Agent 和用户插件要用户在邮箱「设置」里允许，
     或这封邮件是用户「交给 Agent」交给它的）、data.mail（只有未读数）、search.source.mail（全局搜索）；
     mail.draft_save（write，建 / 改草稿：能撤销，Agent 直接调；别的插件调 403 cross_write；没有发送能力）、
     mail.drafts（read，只列调用方自己建的草稿）；
     mail.trash（write，2026-12-03：删一封。IMAP 移到垃圾箱，能撤销，Agent 直接做（总开关关着时问）；cloud-mail 是永久删除，
     ask_if 让那一次 ask=delete 每次问；读邮件的闸门 _gate 同样管它：没允许读邮件时只能删交给它的那封）
事件：mail.received（新邮件，首次回填不发）
新邮件推到手机（2026-12-05，packs/mail/notify.py + otp.py）：账号字段 notify（off / code 只推验证码（默认）/ all），
     cloud-mail 账号字段 fast（15 / 30 / 60 秒，0 = 用分钟档 interval；旧 cloud-mail 账号 = 15 秒）；
     /api/mail/get 的 msg 多 otp（识别出的验证码，没有 = ""；只给浏览器页面，不进能力、事件、日志）
实时收信（2026-12-14，packs/mail/realtime.py + wsclient.py）：cloud-mail 用它自带的 /realtime WebSocket、IMAP（含 Gmail）用 IDLE，
     推送到了马上增量同步（再走上面的验证码推送）；轮询保留兜底（连着时放慢）。账号接口多 realtime：
     {state: live / connecting / fallback / off, via: websocket / idle, label, note, since, last_event}
首页卡片：pack:mail:unread（各账号合并的未读邮件；有待确认的 Agent 草稿时提示数量）
"""
import re
import threading
import time
import urllib.parse

import html as _html
import json
import secrets as _secrets

from packs.mail import drafts, draftweb, notify, oauth, otp, provider, realtime, sanitize, sender, store, sync, trash, views, wizard
from packs.mail.sources import SourceError, make, ERROR_LABEL
from packs.mail.sources import imap as imap_src
from packs.mail.sources import cloudmail as cm_src

MODULES = ()
_STATIC = {"/static/mail.js": ("text/javascript; charset=utf-8", "mail.js"),
           "/static/mail.css": ("text/css; charset=utf-8", "mail.css")}
LIST_MAX = 100
GET_TEXT_MAX = 100000
DANGEROUS_EXT = {"html", "htm", "xhtml", "xht", "shtml", "svg", "svgz", "xml", "xsl", "xslt", "mht", "mhtml", "js",
                 "mjs", "swf", "hta", "php", "jsp", "asp", "aspx", "rdf", "vtt", "exe", "bat", "cmd", "ps1", "vbs"}


def _q1(q, k):
    return (q.get(k) or [""])[0]


def _static(h, u, q):
    ctype, fn = _STATIC[u.path]
    import os
    h.send_pack_file(os.path.join(os.path.dirname(__file__), "static", fn), ctype)


def _same_origin(h):
    return same_origin(h.headers)


def _xwb(h):
    if h.headers.get("X-WB") != "1":
        h.send_json({"ok": False, "msg": "forbidden"}, 403)
        return False
    return True


def _post_ok(h):
    if not _same_origin(h):
        h.send_json({"ok": False, "msg": "forbidden"}, 403)
        return False
    return True


# ---------------------------------------------------------------- 账号：校验与对外形状
def _s(v, n):
    return re.sub(r"[\x00-\x1f\x7f]", "", str(v if v is not None else "")).strip()[:n]


def _int(v, lo, hi, default):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def normalize_account(p, old=None, auth=None):
    """浏览器提交的账号 -> 存盘的账号（不含密码）。不合格 raise ValueError（人话）。
    auth="oauth" 只由 Google 登录回调传（浏览器提交的 auth 字段不认）；已经是 Google 登录的账号保持，邮箱地址不能改。"""
    old = old or {}
    auth = "oauth" if (auth == "oauth" or old.get("auth") == "oauth") else "password"
    if auth == "oauth":
        p = dict(p, kind="imap", preset="gmail", user=old.get("user") or p.get("user"))
    kind = _s(p.get("kind") or old.get("kind") or "imap", 20)
    if kind not in ("imap", "cloudmail"):
        raise ValueError("邮箱类型只能是 IMAP 或 cloud-mail")
    if old and old.get("kind") != kind:
        raise ValueError("不能改邮箱类型：删掉重新添加")
    a = {"id": old.get("id") or store.new_id(), "kind": kind, "created": old.get("created") or int(time.time()),
         "updated": int(time.time())}
    if auth == "oauth":
        a["auth"] = "oauth"
    user = _s(p.get("user"), 254)
    if not user:
        raise ValueError("请填邮箱地址（登录用的账号）")
    if not re.fullmatch(r"[^\s@]{1,128}(@[^\s@]{1,253})?", user):
        raise ValueError("邮箱地址格式不对")
    a["user"] = user
    name = _s(p.get("name"), 20)
    a["name"] = name or user.split("@")[0][:20] or "邮箱"
    color = _s(p.get("color"), 7)
    if not store.COLOR_RE.match(color):
        used = {x.get("color") for x in store.accounts()}
        color = next((c for c in store.PALETTE if c not in used), store.PALETTE[0])
    a["color"] = color.lower()
    a["enabled"] = p.get("enabled", old.get("enabled", True)) is not False
    iv = _int(p.get("interval", old.get("interval")), 1, 1440, 5)
    a["interval"] = min(store.INTERVALS, key=lambda x: abs(x - iv))
    # 新邮件推到手机（2026-12-05）：没给这个字段 = 沿用原来的（旧账号没有 = 按 code，不写盘）；新账号默认 code
    if "notify" in p:
        if p.get("notify") not in notify.MODES:
            raise ValueError("通知方式只能是：不推 / 只推验证码 / 全部新邮件")
        a["notify"] = p["notify"]
    elif old.get("notify") in notify.MODES:
        a["notify"] = old["notify"]
    elif not old:
        a["notify"] = notify.DEFAULT_MODE
    ofast = old.get("fast")
    ofast = ofast if (kind == "cloudmail" and not isinstance(ofast, bool) and ofast in (0,) + sync.FAST_CHOICES) else None
    fast = p["fast"] if "fast" in p else ofast   # 没给 = 沿用（旧账号没有 / 乱值 = 不写，按默认 15 秒）
    if isinstance(fast, str) and fast.strip().isdigit():
        fast = int(fast.strip())
    if fast in (None, "") and not isinstance(fast, bool):
        fast = None
    if fast is not None and (isinstance(fast, bool) or not isinstance(fast, int) or fast not in (0,) + sync.FAST_CHOICES):
        raise ValueError("秒级同步只能选 15 秒、30 秒或 1 分钟")
    a["days"] = _int(p.get("days"), 1, 365, 30)
    a["max"] = _int(p.get("max"), 10, 2000, 500)
    if kind == "imap":
        preset = _s(p.get("preset") or old.get("preset") or "custom", 20)
        if preset in imap_src.UNSUPPORTED:
            raise ValueError(imap_src.UNSUPPORTED[preset])
        if preset not in imap_src.PRESETS:
            raise ValueError("不认识的邮箱服务商")
        pr = imap_src.PRESETS[preset]
        a["preset"] = preset
        if preset == "custom":
            host = _s(p.get("host"), 253).lower()
            if not host or not imap_src.HOST_RE.match(host):
                raise ValueError("请填正确的 IMAP 服务器地址，如 imap.example.com")
            a["host"] = host
            a["port"] = _int(p.get("port"), 1, 65535, 993)
            sec = _s(p.get("security") or "ssl", 10)
            if sec not in ("ssl", "starttls"):
                raise ValueError("只支持 SSL 或 STARTTLS（不加密的连接会把密码明文发出去）")
            a["security"] = sec
        else:
            a["host"], a["port"], a["security"] = pr["host"], pr["port"], pr["security"]
            if preset != "exmail" and "@" not in user:
                raise ValueError("请填完整邮箱地址，如 name@%s" % (pr["domains"][0] if pr["domains"] else "example.com"))
        a["mark_read"] = p.get("mark_read") is True
        if fast:
            raise ValueError("IMAP 邮箱（Gmail / QQ / 163 等）没有秒级同步，最短 2 分钟；要马上收信可以点「立即同步」")
        # 发信服务器（2026-12-02，可空 = 按服务商 / 收信服务器推断；Google 登录的固定 smtp.gmail.com:465）
        sh = _s(p.get("smtp_host"), 253).lower()
        if sh and (not imap_src.HOST_RE.match(sh) or auth == "oauth"):
            raise ValueError("发信服务器地址不对，如 smtp.example.com（不知道就留空，自动推断）" if auth != "oauth"
                             else "Google 登录的账号固定用 smtp.gmail.com 发信，不用填发信服务器")
        sp = p.get("smtp_port")
        if sp in (None, "", 0, "0"):
            sp = 0
        else:
            try:
                sp = int(sp)
            except (TypeError, ValueError):
                raise ValueError("发信端口要是数字（一般 465 或 587）")
            if not 1 <= sp <= 65535:
                raise ValueError("发信端口要是 1–65535（一般 465 或 587）")
        if sh:
            a["smtp_host"] = sh
        if sp and auth != "oauth":
            a["smtp_port"] = sp
    else:
        base = cm_src.norm_base(p.get("base"))
        if not base:
            raise ValueError("cloud-mail 地址要是 https:// 开头的网址，如 https://mail.example.com")
        if "@" not in user:
            raise ValueError("cloud-mail 登录邮箱要填完整地址")
        a["base"] = base
        a["preset"] = "cloudmail"
        addr = _s(p.get("cm_address"), 254).lower()
        if addr and not re.fullmatch(r"[^\s@]{1,128}@[^\s@]{1,253}", addr):
            raise ValueError("要收取的邮箱地址格式不对（可以留空 = 登录邮箱）")
        a["cm_address"] = addr
        # 秒级同步（2026-12-05，用户定 cloud-mail 默认 15 秒）：旧账号没有这个字段 = 15 秒（sync.fast_s，不写盘）
        if fast is not None:
            a["fast"] = fast
        elif not old:
            a["fast"] = sync.FAST_DEFAULT
        # 显示该服务下所有地址的邮件（2026-12-03）：新账号默认开；没给这个字段 = 沿用原来的（旧账号没有 = 按 want_all 推断，
        # 不写盘，保持「旧账号自动生效」）
        if "cm_all" in p:
            if not isinstance(p.get("cm_all"), bool):
                raise ValueError("「显示所有地址的邮件」只能是开或关")
            a["cm_all"] = p["cm_all"]
        elif isinstance(old.get("cm_all"), bool):
            a["cm_all"] = old["cm_all"]
        elif not old:
            a["cm_all"] = True
        a["mark_read"] = False
    # 分组（服务商，2026-12-02）：没给这个字段 = 沿用原来的（旧账号没有 = 自动）；"" / "auto" = 自动识别
    a["provider_set"] = provider.clean_set(p["provider_set"]) if "provider_set" in p else (
        old.get("provider_set") if old.get("provider_set") in provider.BY_ID else "")
    # 同一个邮箱不加两次（多个 Gmail 可以，但同一个 Gmail 地址只能一份）
    sig = (a["kind"], (a.get("host") or a.get("base") or "").lower(), a["user"].lower(), a.get("cm_address", ""))
    for x in store.accounts():
        if x["id"] == a["id"]:
            continue
        if (x.get("kind"), (x.get("host") or x.get("base") or "").lower(), str(x.get("user") or "").lower(),
                x.get("cm_address", "")) == sig:
            raise ValueError("这个邮箱已经添加过了（%s）" % x.get("name"))
    return a


def preset_info():
    out = []
    for k, p in imap_src.PRESETS.items():
        out.append({"id": k, "kind": "imap", "label": p["label"], "host": p["host"], "port": p["port"],
                    "security": p["security"], "pw_label": p["pw_label"], "help": p["help"]})
    out.append({"id": "cloudmail", "kind": "cloudmail", "label": "cloud-mail（自建）", "host": "", "port": 0, "security": "",
                "pw_label": "cloud-mail 密码",
                "help": "填你自己部署的 cloud-mail 网址和登录邮箱 / 密码。开着「显示该服务下所有地址的邮件」时要用管理员账号"
                        "（或有「全部邮件」权限的用户），否则只能显示这个用户名下的地址；只收一个地址时建议单独建一个普通用户，"
                        "「收取地址」填要收的那个（留空 = 登录邮箱）。"})
    for k, why in imap_src.UNSUPPORTED.items():
        out.append({"id": k, "kind": "", "label": "Outlook / Hotmail（不支持）", "unsupported": True, "help": why})
    return out


def _preset_label(a):
    if a.get("kind") == "cloudmail":
        return "cloud-mail"
    return (imap_src.PRESETS.get(a.get("preset")) or {}).get("label") or "IMAP"


def public_account(a, counts=None):
    st = sync.status_of(a["id"])
    c = (counts or {}).get(a["id"]) or {"total": 0, "unread": 0}
    keep = ("id", "kind", "preset", "name", "color", "enabled", "interval", "user", "host", "port", "security", "base",
            "cm_address", "days", "max", "mark_read", "created", "updated", "smtp_host", "smtp_port")
    out = {k: a.get(k) for k in keep if k in a}
    out["notify"] = notify.mode_of(a)            # 2026-12-05：生效值（旧账号没有字段 = code）
    out["interval_s"] = sync.interval_s(a)
    if a.get("kind") == "cloudmail":
        out["fast"] = sync.fast_s(a)
    out["preset_label"] = _preset_label(a)
    out.update(provider.public(a))   # provider / provider_label / provider_mark / provider_color / name_short …（2026-12-02）
    out["has_secret"] = store.has_secret(a["id"])
    out["auth"] = "oauth" if a.get("auth") == "oauth" else "pw"   # 不用 "password" 这个词：接口里不出现 password 字样
    if out["auth"] == "oauth":
        out["auth_label"] = "Google 登录"
        out["token"] = ("reauth" if (st.get("paused") == "reauth" or st.get("error_kind") == "reauth")
                        else "ok" if out["has_secret"] else "missing")
    else:
        out["auth_label"] = (imap_src.PRESETS.get(a.get("preset")) or {}).get("pw_label") or "密码"
        out["token"] = ""
    out["status"] = {"running": bool(st.get("running")), "last_ok": int(st.get("last_ok") or 0),
                     "last_try": int(st.get("last_try") or 0), "error": st.get("last_error") or "",
                     "error_kind": st.get("error_kind") or "", "error_label": ERROR_LABEL.get(st.get("error_kind") or "", ""),
                     "paused": st.get("paused") or "", "next_at": int(st.get("next_at") or 0),
                     "partial": bool(st.get("partial"))}
    out["realtime"] = realtime.public(a)   # 实时收信状态（2026-12-14）：live 已连接 / connecting / fallback 轮询兜底 / off
    out["count"] = c
    out["send"] = sender.describe(a)   # {can_send, label, note}：发信方式（2026-12-02）
    if a.get("kind") == "cloudmail":
        out.update(cm_public(a))
    return out


def cm_public(a):
    """cloud-mail 账号的「所有地址」状态（2026-12-03）：cm_all 设置（生效值）、cm_scope 实际模式和降级提示、cm_addrs 收件地址。"""
    st = store.get_state(a["id"])
    mode = st.get("cm_mode") if st.get("cm_mode") in cm_src.MODES else ""
    want = cm_src.want_all(a)
    note = str(st.get("cm_note") or "")[:300] if want else ""
    if want and mode == "one":
        note = ""   # 刚打开、还没同步过：下一轮就按新设置取
    return {"cm_all": want, "cm_scope": {"mode": mode, "note": note, "own": [x for x in (st.get("cm_own") or [])
                                                                              if isinstance(x, str)][:30]},
            "cm_addrs": store.addr_counts(a["id"]) if (want and mode in ("user", "all")) else []}


def _accounts_public():
    cnt = store.counts()
    return [public_account(a, cnt) for a in store.accounts()]


def _acct_map():
    return {a["id"]: a for a in store.accounts()}


# ---------------------------------------------------------------- 邮件：对外形状
def _row_public(r, amap):
    a = amap.get(r["account"]) or {}
    return {"id": r["id"], "account": r["account"], "account_name": a.get("name") or "", "color": a.get("color") or "#94a3b8",
            "provider": provider.of(a) if a else "", "date": int(r["date"] or 0), "from_name": r.get("from_name") or "", "from_addr": r.get("from_addr") or "",
            "subject": r.get("subject") or "", "snippet": r.get("snippet") or "", "unread": store.is_unread(r),
            "has_att": bool(r.get("has_att")), "size": int(r.get("size") or 0),
            "to_addr": (cm_src.bare_addr(r.get("to_addr")) if a.get("kind") == "cloudmail" else "")}


def _tzd():
    from wbcore.util import user_tz_display
    return user_tz_display()


def _from_text(r):
    n, a = r.get("from_name") or "", r.get("from_addr") or ""
    return ("%s <%s>" % (n, a)) if n and a else (n or a or "（未知发件人）")


def _bj(ts):
    """邮件时间给 Agent 看：2026-12-06 起按用户设备时区（util.user_tzinfo，没上报 = 北京）。名字沿用。"""
    from datetime import datetime
    from wbcore.util import user_tzinfo
    try:
        return datetime.fromtimestamp(int(ts), user_tzinfo()).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _ensure_body(m, acct):
    """lazy 的邮件：去服务器取正文，存回缓存。失败返回 (m, 错误人话)。"""
    if m.get("body_state") != "lazy":
        return m, ""
    if not acct:
        return m, "账号已删除，取不了正文"
    src = None
    try:
        src = make(acct, store.get_secret(acct["id"]))
        full = src.fetch_body(m["skey"])
    except SourceError as e:
        return m, e.msg
    finally:
        if src is not None:
            src.close()
    store.update_body(m["id"], full)
    return store.get_msg(m["id"]) or m, ""


def _detail(m, amap, text_max=GET_TEXT_MAX):
    a = amap.get(m["account"]) or {}
    atts = [{"i": x.get("idx"), "name": x.get("name") or "附件", "mime": x.get("mime") or "", "size": int(x.get("size") or 0)}
            for x in (m.get("atts") or []) if not x.get("inline")]
    text = m.get("text") or ""
    return {"id": m["id"], "account": m["account"], "account_name": a.get("name") or "", "color": a.get("color") or "#94a3b8",
            "account_user": a.get("user") or "", "provider": provider.of(a) if a else "", "date": int(m["date"] or 0), "date_text": _bj(m["date"]),
            "from_name": m.get("from_name") or "", "from_addr": m.get("from_addr") or "", "to": m.get("to_addr") or "",
            "to_addr": cm_src.bare_addr(m.get("to_addr")) if a.get("kind") == "cloudmail" else "",
            "cc": m.get("cc") or "", "subject": m.get("subject") or "", "unread": store.is_unread(m),
            "has_html": bool(m.get("html")), "text": text[:text_max], "text_truncated": len(text) > text_max,
            "atts": atts, "body_state": m.get("body_state") or "full", "size": int(m.get("size") or 0),
            "trash": trash.describe(a or None)}


# ---------------------------------------------------------------- 浏览器接口
def api_list(h, u, q):
    if not _xwb(h):
        return
    amap = _acct_map()
    account = _q1(q, "account")
    if account and account not in amap:
        h.send_json({"ok": False, "msg": "没有这个账号"}, 404)
        return
    prov = _q1(q, "provider")
    if prov and prov not in provider.BY_ID:
        h.send_json({"ok": False, "msg": "不认识的邮箱类型"}, 400)
        return
    ids = [i for i, a in amap.items() if not prov or provider.of(a) == prov]
    before = None
    b = _q1(q, "before")
    if b:
        mb = re.fullmatch(r"(\d{1,12}):(m[0-9a-f]{23})", b)
        if not mb:
            h.send_json({"ok": False, "msg": "before 格式不对"}, 400)
            return
        before = (int(mb.group(1)), mb.group(2))
    to = _q1(q, "to")
    if to:
        to = cm_src.bare_addr(to)
        if not to:
            h.send_json({"ok": False, "msg": "收件地址格式不对"}, 400)
            return
    limit = _int(_q1(q, "limit"), 1, LIST_MAX, 50)
    from wbcore import search as S
    words = S.parse_words(_q1(q, "q")[:200])
    if account and account not in ids:
        rows, more = [], False   # 账号不属于这个服务商：空
    else:
        rows, more = store.list_msgs(ids, account, _q1(q, "unread") == "1", words, before, limit, to_addr=to)
    accts = _accounts_public()
    h.send_json({"ok": True, "items": [_row_public(r, amap) for r in rows], "more": more, "accounts": accts,
                 "unread": sum(a["count"]["unread"] for a in accts), "settings": store.settings(), "now": int(time.time()),
                 "providers": provider.catalog()})


def api_status(h, u, q):
    if not _xwb(h):
        return
    accts = _accounts_public()
    h.send_json({"ok": True, "accounts": accts, "unread": sum(a["count"]["unread"] for a in accts),
                 "running": any(a["status"]["running"] for a in accts), "now": int(time.time())})


def api_get(h, u, q):
    if not _xwb(h):
        return
    m = store.get_msg(_q1(q, "id"))
    if not m:
        h.send_json({"ok": False, "msg": "邮件不在了（可能已被删除或清理）"}, 404)
        return
    amap = _acct_map()
    m, err = _ensure_body(m, amap.get(m["account"]))
    out = _detail(m, amap)
    out["body_error"] = err
    out["blocked"] = api_body_info(m)
    out["otp"] = otp.extract(m.get("subject"), m.get("text"), m.get("html")) or ""   # 2026-12-05：读信页顶部「复制」条
    h.send_json({"ok": True, "msg": out})


def _send_doc(h, body, allow_remote, code=200):
    data = sanitize.document(body).encode("utf-8")
    h.send_response(code)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Content-Security-Policy", sanitize.csp(allow_remote))
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Referrer-Policy", "no-referrer")
    h.send_header("X-Frame-Options", "SAMEORIGIN")
    h.send_header("Cache-Control", "no-store")
    h.end_headers()
    h.wfile.write(data)


def _fetch_ok(h):
    """iframe / 下载链接带不了 X-WB：只认同源的（Sec-Fetch-Site 有就必须是 same-origin / none）。"""
    site = h.headers.get("Sec-Fetch-Site", "")
    return site in ("", "same-origin", "none")


def api_body(h, u, q):
    if not _fetch_ok(h):
        h.send_json({"ok": False, "msg": "forbidden"}, 403)
        return
    m = store.get_msg(_q1(q, "id"))
    if not m:
        _send_doc(h, '<p style="color:#64748b">邮件不在了（可能已被删除或清理）。</p>', False, 404)
        return
    allow = _q1(q, "img") == "1"
    if m.get("html"):
        body = sanitize.sanitize_html(m["html"], allow, store.inline_of(m["id"]))[0]
    else:
        body = sanitize.text_to_html(m.get("text") or "")
    if m.get("body_state") == "lazy":
        body = '<p style="color:#64748b">正文还没取到，关掉重新打开试试。</p>' + body
    _send_doc(h, body, allow)


def api_body_info(m):
    """给 /api/mail/get 补「拦了几张远程图」（不生成整份 HTML 也要算，所以单独跑一遍清洗）。"""
    if not m.get("html"):
        return 0
    _, n = sanitize.sanitize_html(m["html"], False, {})
    return n


def _disp_name(name):
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "attachment"
    return "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, urllib.parse.quote(name[:180], safe=""))


def api_att(h, u, q):
    if not _fetch_ok(h):
        h.send_json({"ok": False, "msg": "forbidden"}, 403)
        return
    m = store.get_msg(_q1(q, "id"))
    try:
        idx = int(_q1(q, "i"))
    except ValueError:
        idx = -1
    att = next((a for a in (m or {}).get("atts") or [] if a.get("idx") == idx), None) if m else None
    if not m or not att:
        h.send_json({"ok": False, "msg": "附件不在了"}, 404)
        return
    acct = store.account(m["account"])
    if not acct:
        h.send_json({"ok": False, "msg": "账号已删除，下载不了附件"}, 404)
        return
    if int(att.get("size") or 0) > imap_src.MSG_FETCH_MAX:
        h.send_json({"ok": False, "msg": "附件太大，请到邮箱网页版下载"}, 413)
        return
    src = None
    try:
        src = make(acct, store.get_secret(acct["id"]))
        if acct["kind"] == "cloudmail":
            name, ctype, data = src.fetch_attachment(m["skey"], idx, m.get("atts"))
        else:
            name, ctype, data = src.fetch_attachment(m["skey"], idx)
    except SourceError as e:
        h.send_json({"ok": False, "msg": e.msg}, 502 if e.kind in ("network", "timeout", "protocol", "auth") else 400)
        return
    finally:
        if src is not None:
            src.close()
    name = att.get("name") or name or "附件"
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in DANGEROUS_EXT or not re.fullmatch(r"[a-z0-9.+-]{1,60}/[a-z0-9.+-]{1,80}", ctype or ""):
        ctype = "application/octet-stream"
    if ctype.startswith(("text/html", "image/svg", "application/xhtml", "application/xml", "text/xml", "text/javascript")):
        ctype = "application/octet-stream"
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Content-Disposition", _disp_name(name))
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
    h.send_header("Cache-Control", "private, no-store")
    h.end_headers()
    h.wfile.write(data)


def _google_public(h):
    """设置 / 向导要的 Google 客户端状态（不含密钥）+ 按当前地址算好的向导填写值。"""
    g = oauth.public_config(h)
    g["wizard"] = wizard.site_values(h)
    return g


def api_accounts(h, u, q):
    if not _xwb(h):
        return
    h.send_json({"ok": True, "accounts": _accounts_public(), "presets": preset_info(), "settings": store.settings(),
                 "intervals": list(store.INTERVALS), "fast_choices": list(sync.FAST_CHOICES),
                 "notify_modes": list(notify.MODES), "palette": store.PALETTE, "limit": store.ACCOUNTS_MAX,
                 "cache_bytes": store.cache_bytes(), "google": _google_public(h), "providers": provider.catalog()})


def api_save(h, p):
    if not _post_ok(h):
        return
    aid = _s(p.get("id"), 20)
    old = store.account(aid) if aid else None
    if aid and not old:
        h.send_json({"ok": False, "msg": "这个账号已不存在，请刷新"}, 404)
        return
    pw = p.get("password")
    if pw is not None and not isinstance(pw, str):
        h.send_json({"ok": False, "msg": "密码格式不对"}, 400)
        return
    pw = (pw or "").strip("\r\n")
    if len(pw) > store.PASSWORD_MAX:
        h.send_json({"ok": False, "msg": "密码太长"}, 400)
        return
    if not old and p.get("auth") == "oauth":
        h.send_json({"ok": False, "msg": "Google 登录的账号请点「用 Google 登录」添加"}, 400)
        return
    if old and old.get("auth") == "oauth":
        pw = ""   # Google 登录的账号没有密码：只改显示名、颜色、间隔这些
    try:
        a = normalize_account(p, old)
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    if not old and not pw:
        h.send_json({"ok": False, "msg": "请填密码 / 授权码"}, 400)
        return
    try:
        store.put_account(a)
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    changed_login = (not old) or bool(pw) or any((old or {}).get(k) != a.get(k) for k in ("host", "port", "security", "user", "base", "cm_address"))
    if pw:
        store.set_secret(a["id"], pw)
    if changed_login:
        cm_src.forget_token(a["id"])
        sync.resume(a["id"])
    if old and any(old.get(k) != a.get(k) for k in ("host", "user", "base", "cm_address")):
        # 换了服务器 / 账号：旧缓存不是这个邮箱的了
        sync.cancel(a["id"])
        store.purge_account_cache(a["id"])
    cm_flip = bool(old) and a.get("kind") == "cloudmail" and cm_src.want_all(old) != cm_src.want_all(a)
    if cm_flip:
        sync.resume(a["id"])   # 开 / 关了「所有地址」：下一轮马上按新范围同步（变窄会清掉别的地址的缓存）
    if old and sync.interval_s(old) != sync.interval_s(a):
        sync.reschedule(a["id"], a)   # 改短了间隔：不用等原来排好的下一次（2026-12-05）
    if a.get("enabled"):
        sync.kick(force=[a["id"]] if (changed_login or cm_flip) else None)
    sync.realtime_nudge()   # 改了服务器 / 密码 / 停用：实时连接按新配置重起或停掉（2026-12-14）
    h.send_json({"ok": True, "account": public_account(a, store.counts()), "accounts": _accounts_public()})


def api_delete(h, p):
    if not _post_ok(h):
        return
    aid = _s(p.get("id"), 20)
    if not store.account(aid):
        h.send_json({"ok": False, "msg": "这个账号已不存在"}, 404)
        return
    sync.cancel(aid)
    realtime.stop(aid)   # 删账号：实时连接马上断开（2026-12-14）
    rt = store.get_oauth(aid).get("refresh_token") or ""
    store.drop_account(aid)
    drafts.drop_account(aid)   # 没发出的草稿留着（发件账号清空，可换一个账号发），已发送记录删掉
    cm_src.forget_token(aid)
    oauth.forget(aid)
    revoked = bool(oauth.revoke_async(rt))   # 后台吊销 Google 令牌，失败不影响删除
    h.send_json({"ok": True, "accounts": _accounts_public(), "revoking": revoked})


def api_test(h, p):
    if not _post_ok(h):
        return
    aid = _s(p.get("id"), 20)
    old = store.account(aid) if aid else None
    if aid and not old:
        h.send_json({"ok": False, "msg": "这个账号已不存在，请刷新"}, 404)
        return
    pw = p.get("password") if isinstance(p.get("password"), str) else ""
    try:
        cfg = normalize_account(p, old) if (p.get("user") or not old) else dict(old)
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    cfg["id"] = old["id"] if old else "test-" + str(int(time.time() * 1000))
    secret = pw or (store.get_secret(old["id"]) if old else "")
    is_oauth = bool(old and old.get("auth") == "oauth")
    if is_oauth:
        cfg, secret = dict(old), ""
    if not secret and not is_oauth:
        h.send_json({"ok": False, "msg": "请填密码 / 授权码"}, 400)
        return
    src = None
    try:
        src = make(cfg, secret)
        out = src.test_connection()
    except SourceError as e:
        h.send_json({"ok": False, "msg": e.msg, "kind": e.kind, "label": ERROR_LABEL.get(e.kind, "")})
        return
    finally:
        if src is not None:
            src.close()
        if not old:
            cm_src.forget_token(cfg["id"])
    if old and not pw:
        sync.resume(old["id"])   # 用存着的密码测试通过：解除认证暂停
    h.send_json({"ok": True, "msg": out.get("info") or "连接成功", "warn": out.get("warn") or "",
                 "addresses": out.get("addresses") or []})


def api_sync(h, p):
    if not _post_ok(h):
        return
    aid = _s(p.get("id"), 20)
    accts = store.accounts()
    if aid:
        a = next((x for x in accts if x["id"] == aid), None)
        if not a:
            h.send_json({"ok": False, "msg": "这个账号已不存在"}, 404)
            return
        ids = [aid]
    else:
        ids = [x["id"] for x in accts if x.get("enabled", True)]
    for i in ids:
        sync.resume(i)
    started = sync.kick(force=ids)
    h.send_json({"ok": True, "started": started, "running": sorted(sync.running()), "accounts": _accounts_public()})


def api_read(h, p):
    if not _post_ok(h):
        return
    ids = p.get("ids")
    if not isinstance(ids, list) or not ids or len(ids) > 500:
        h.send_json({"ok": False, "msg": "要标哪些邮件？"}, 400)
        return
    read = p.get("read") is not False
    ids = [str(x) for x in ids if store.MSG_ID_RE.match(str(x))]
    n = store.set_read(ids, read)
    if read:
        _server_mark(ids)
    h.send_json({"ok": True, "updated": n, "unread": sum(c["unread"] for c in store.counts().values())})


def _trash_err(h, e):
    body = {"ok": False, "msg": e.msg}
    if e.extra.get("need_confirm"):
        body.update(code="need_confirm", permanent=True)
    if e.extra.get("kind"):
        body["kind"] = e.extra["kind"]
    h.send_json(body, e.code)


def api_trash(h, p):
    """删除一封（2026-12-03）：IMAP 移到服务器垃圾箱（回 undoable: true，页面出「撤销」提示条）；
    cloud-mail 永久删除，要 confirm: true。"""
    if not _post_ok(h):
        return
    mid = str(p.get("id") or "")
    if not store.MSG_ID_RE.match(mid) or set(p) - {"id", "confirm"}:
        h.send_json({"ok": False, "msg": "要删哪封？"}, 400)
        return
    try:
        out = trash.trash(mid, confirm_permanent=p.get("confirm") is True)
    except trash.TrashError as e:
        _trash_err(h, e)
        return
    out["unread"] = sum(c["unread"] for c in store.counts().values())
    out["id"] = mid
    h.send_json(out)


def api_untrash(h, p):
    """撤销删除：从垃圾箱移回收件箱（2026-12-03）。"""
    if not _post_ok(h):
        return
    mid = str(p.get("id") or "")
    if not store.MSG_ID_RE.match(mid) or set(p) - {"id"}:
        h.send_json({"ok": False, "msg": "要撤销哪封？"}, 400)
        return
    try:
        out = trash.untrash(mid)
    except trash.TrashError as e:
        _trash_err(h, e)
        return
    out["unread"] = sum(c["unread"] for c in store.counts().values())
    h.send_json(out)


def _server_mark(ids):
    """账号勾了「打开时在服务器标记已读」的，后台去服务器上 STORE \\Seen（失败只打日志）。"""
    jobs = []
    for mid in ids[:20]:
        m = store.get_msg(mid)
        a = store.account(m["account"]) if m else None
        if m and a and a.get("mark_read") and a.get("kind") == "imap" and m.get("unread"):
            jobs.append((a, m))
    if not jobs:
        return

    def run():
        for a, m in jobs:
            src = None
            try:
                src = make(a, store.get_secret(a["id"]))
                src.mark_read(m["skey"])
            except SourceError as e:
                print("[mail] 服务器标记已读失败（%s）：%s" % (a["id"], e.msg), flush=True)
            except Exception as e:
                print("[mail] 服务器标记已读出错：%r" % (e,), flush=True)
            finally:
                if src is not None:
                    src.close()
    threading.Thread(target=run, daemon=True, name="mail-mark").start()


def api_settings(h, p):
    if not _post_ok(h):
        return
    patch = {}
    if "agent_read" in p:
        patch["agent_read"] = p.get("agent_read") is True
    if "cache_mb" in p:
        patch["cache_mb"] = _int(p.get("cache_mb"), store.CACHE_MB_RANGE[0], store.CACHE_MB_RANGE[1], 512)
    gid, gsec = p.get("google_client_id"), p.get("google_client_secret")
    if (gid is not None and not isinstance(gid, str)) or (gsec is not None and not isinstance(gsec, str)):
        h.send_json({"ok": False, "msg": "客户端 ID / 密钥格式不对"}, 400)
        return
    pub = {}
    try:   # 公开页的应用名 / 联系邮箱：先全部校验，再写
        if "public_app_name" in p:
            pub["app_name"] = legal.clean_name(p.get("public_app_name"))
        if "public_contact" in p:
            pub["contact_email"] = legal.clean_email(p.get("public_contact"))
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    try:
        if p.get("google_clear") is True:
            oauth.save_client(clear=True)
        elif gid is not None or gsec:
            oauth.save_client(gid, gsec)
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    if pub:
        legal.save_info(**pub)
    st = store.save_settings(patch) if patch else store.settings()
    h.send_json({"ok": True, "settings": st, "google": _google_public(h)})


def api_oauth_check(h, p):
    """「检查配置」：会联网（公开页、Google token 端点），所以是 POST（登录 + X-WB + 同源 + 64KB 由内核 / 本包查）。"""
    if not _post_ok(h):
        return
    r = wizard.check(h)
    h.send_json({"ok": True, "check": r, "google": _google_public(h)})


# ---------------------------------------------------------------- 用 Google 登录（packs/mail/oauth.py）
def api_oauth_start(h, p):
    if not _post_ok(h):
        return
    aid = _s(p.get("account"), 20)
    old = store.account(aid) if aid else None
    if aid and not old:
        h.send_json({"ok": False, "msg": "这个账号已不存在，请刷新"}, 404)
        return
    if old and old.get("auth") != "oauth" and old.get("preset") != "gmail":
        h.send_json({"ok": False, "msg": "只有 Gmail 账号能用 Google 登录"}, 400)
        return
    if not old and len(store.accounts()) >= store.ACCOUNTS_MAX:
        h.send_json({"ok": False, "msg": "最多添加 %d 个邮箱账号" % store.ACCOUNTS_MAX}, 400)
        return
    if not oauth.configured():
        h.send_json({"ok": False, "msg": "还没设置 Google OAuth 客户端：先到「设置」里填客户端 ID 和客户端密钥",
                     "need_setup": True}, 400)
        return
    try:
        url = oauth.begin(h.cookie("wb_sess"), oauth.redirect_uri(h), mode=_s(p.get("mode"), 10),
                          account=aid, login_hint=(old or {}).get("user") or "")
    except ValueError as e:
        h.send_json({"ok": False, "msg": str(e)}, 400)
        return
    h.send_json({"ok": True, "url": url})


def _oauth_finish(st, code):
    """换令牌 -> 邮箱 -> 新建 / 更新账号。返回 (账号, 人话)；出错 raise ValueError。"""
    tokens = oauth.exchange_code(code, st["verifier"], st["redirect"])
    if not oauth.has_mail_scope(tokens):
        raise ValueError("授权时没勾选「阅读、撰写、发送和永久删除 Gmail 邮件」这一项，工作台收不了信：请重新登录并勾上")
    email = oauth.email_of(tokens)
    if not tokens.get("refresh_token"):
        raise ValueError("Google 没给长期令牌（refresh token）：请重新点「用 Google 登录」（会要求重新同意）")
    old = None
    for x in store.accounts():
        if x.get("kind") == "imap" and (x.get("host") or "").lower() == "imap.gmail.com" and \
                str(x.get("user") or "").lower() == email:
            old = x
            break
    if old:
        a = normalize_account(dict(old, user=email), dict(old, user=email), auth="oauth")
        store.put_account(a)
        oauth.save_tokens(a["id"], tokens)      # 替换掉原来的令牌 / 应用专用密码
        msg = "已重新登录 %s" % email if old.get("auth") == "oauth" else "%s 已改为用 Google 登录" % email
    else:
        a = normalize_account({"kind": "imap", "preset": "gmail", "user": email}, None, auth="oauth")
        store.put_account(a)
        oauth.save_tokens(a["id"], tokens)
        msg = "已添加 %s，正在同步最近的邮件…" % email
    sync.resume(a["id"], clear_error=True)
    if a.get("enabled", True):
        sync.kick(force=[a["id"]])
    return a, msg


_CB_JS = (
    "(function(){var d=JSON.parse(document.getElementById('d').textContent),o=location.origin,sent=false;"
    "d.type='wbm-oauth';"
    "try{if(window.opener&&!window.opener.closed){window.opener.postMessage(d,o);sent=true;}}catch(e){}"
    "try{var c=new BroadcastChannel('wbm-oauth');c.postMessage(d);c.close();sent=true;}catch(e){}"
    "try{history.replaceState(null,'','/api/mail/oauth/callback');}catch(e){}"
    "var back='/?mode=mail&view=accounts&oauth='+(d.ok?'ok':'err')+'&oauth_msg='+encodeURIComponent(d.msg||'');"
    "if(d.mode==='page'||!sent){location.replace(back);return;}"
    "try{window.close();}catch(e){}"
    "setTimeout(function(){document.getElementById('t').textContent='可以关闭这个窗口了。';"
    "var a=document.getElementById('a');a.hidden=false;a.href=back;},600);})();")


def _oauth_page(h, ok, msg, mode, aid=""):
    nonce = _secrets.token_urlsafe(16)
    data = json.dumps({"ok": bool(ok), "msg": msg[:200], "mode": mode, "id": aid}, ensure_ascii=False)
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    body = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="robots" content="noindex"><title>%s</title><style>body{font:15px/1.6 system-ui,-apple-system,"PingFang SC",sans-serif;'
            'margin:0;display:grid;place-items:center;min-height:100vh;background:#f8fafc;color:#1e293b}main{max-width:420px;padding:24px;'
            'text-align:center}b{display:block;font-size:18px;margin-bottom:6px;color:%s}a{color:#0f766e}</style></head><body><main>'
            '<b>%s</b><p>%s</p><p id="t">正在返回邮箱…</p><p><a id="a" href="/?mode=mail&amp;view=accounts" hidden>返回邮箱</a></p></main>'
            '<script type="application/json" id="d">%s</script><script nonce="%s">%s</script></body></html>') % (
        "Google 登录" + ("成功" if ok else "没成功"), "#0f766e" if ok else "#dc2626",
        "Google 登录成功" if ok else "Google 登录没成功", _html.escape(msg), data, nonce, _CB_JS)
    h.send_html(body, 200, [
        ("Content-Security-Policy", "default-src 'none'; script-src 'nonce-%s'; style-src 'unsafe-inline'; base-uri 'none'; "
                                    "form-action 'none'; frame-ancestors 'none'" % nonce),
        ("Referrer-Policy", "no-referrer"), ("X-Robots-Tag", "noindex")])


def api_oauth_callback(h, u, q):
    """Google 跳回来的顶层 GET：内核已核过登录（SameSite=Lax 的会话 cookie 会带上）。
    不要求 X-WB / 同源（是从 accounts.google.com 跳回来的），靠一次性、绑定会话、10 分钟过期的 state。"""
    state = _q1(q, "state")[:120]
    mode = oauth.state_mode(state)
    st, why = oauth.take_state(state, h.cookie("wb_sess"))
    if not st:
        _oauth_page(h, False, why, mode)
        return
    mode = st["mode"]
    err = _q1(q, "error")[:60]
    if err:
        _oauth_page(h, False, "你取消了 Google 登录" if err == "access_denied" else "Google 返回错误：%s" % re.sub(r"[^\w.-]", "", err), mode)
        return
    code = _q1(q, "code")
    if not code or len(code) > 2048:
        _oauth_page(h, False, "Google 没有返回授权码，请重新登录", mode)
        return
    try:
        a, msg = _oauth_finish(st, code)
    except ValueError as e:
        _oauth_page(h, False, str(e), mode)
        return
    except SourceError as e:
        _oauth_page(h, False, e.msg, mode)
        return
    _oauth_page(h, True, msg, mode, a["id"])


# ---------------------------------------------------------------- 能力（Agent / 插件）
def _member(aid, conv):
    if conv == aid:
        return True
    if conv.startswith("g-"):
        try:
            g = chat_mod.group_get(conv) or {}
        except Exception:
            return False
        return aid in (g.get("members") or [])
    return False


def _gate(ctx, cap, mid=None):
    """邮件是隐私：Agent 和用户插件读要用户在邮箱「设置」里允许；没允许时 Agent 只能读用户交给它的那封。
    第一方包、内核、用户自己不受限。允许的访问都记 data/mail/access.log（不记内容）。"""
    caller = str(getattr(ctx, "caller", "") or "")
    agent = str(getattr(ctx, "agent", "") or "")
    if not agent and not caller.startswith("plugin:"):
        return
    if store.settings().get("agent_read"):
        return
    if agent and mid and any(_member(agent, c) for c in store.handoff_convs(mid)):
        return
    raise PermissionError("邮件是隐私，用户还没允许 Agent / 插件读取邮件：请用户在「邮箱」页「设置」里打开"
                          "「允许 Agent 和插件读取邮件」，或在某封邮件上点「交给 Agent」把那一封交给你")


def _who(ctx):
    return str(getattr(ctx, "agent", "") or getattr(ctx, "caller", "") or "-")


def _summary(r, amap):
    a = amap.get(r["account"]) or {}
    return {"id": r["id"], "account": a.get("name") or "", "account_id": r["account"], "from": _from_text(r),
            "subject": r.get("subject") or "", "snippet": r.get("snippet") or "", "date": _bj(r["date"]),
            "unread": store.is_unread(r), "has_att": bool(r.get("has_att")), "url": "/?mode=mail&id=" + r["id"]}


def _acct_arg(args, amap):
    v = str(args.get("account") or "").strip()
    if not v:
        return ""
    if v in amap:
        return v
    for a in amap.values():   # 也认显示名 / 邮箱地址
        if v.lower() in (str(a.get("name") or "").lower(), str(a.get("user") or "").lower()):
            return a["id"]
    raise ValueError("没有这个邮箱账号：%s（用 mail.accounts 看有哪些）" % v[:40])


def cap_accounts(args, ctx):
    cnt = store.counts()
    out = []
    for a in store.accounts():
        st = sync.status_of(a["id"])
        out.append({"id": a["id"], "name": a.get("name"), "address": a.get("user"), "type": _preset_label(a),
                    "provider": provider.of(a), "provider_label": provider.BY_ID[provider.of(a)]["label"],
                    "enabled": a.get("enabled", True), "unread": (cnt.get(a["id"]) or {}).get("unread", 0),
                    "cached": (cnt.get(a["id"]) or {}).get("total", 0), "last_sync": _bj(st.get("last_ok") or 0),
                    "error": st.get("last_error") or ""})
    return {"ok": True, "accounts": out, "agent_read": bool(store.settings().get("agent_read"))}


def cap_list(args, ctx):
    _gate(ctx, "mail.list")
    amap = _acct_map()
    acct = _acct_arg(args, amap)
    limit = _int(args.get("limit"), 1, 50, 20)
    rows, more = store.list_msgs(list(amap), acct, bool(args.get("unread")), None, None, limit)
    items = [_summary(r, amap) for r in rows]
    store.audit(_who(ctx), "mail.list", [x["id"] for x in items])
    return {"ok": True, "items": items, "more": more}


def cap_search(args, ctx):
    _gate(ctx, "mail.search")
    from wbcore import search as S
    words = S.parse_words(args.get("q") or "")
    if not words:
        raise ValueError("q 要有关键词")
    amap = _acct_map()
    acct = _acct_arg(args, amap)
    limit = _int(args.get("limit"), 1, 50, 20)
    rows, more = store.list_msgs(list(amap), acct, bool(args.get("unread")), words, None, limit)
    items = [_summary(r, amap) for r in rows]
    store.audit(_who(ctx), "mail.search", [x["id"] for x in items])
    return {"ok": True, "items": items, "more": more}


def cap_get(args, ctx):
    mid = str(args.get("id") or "")
    if not store.MSG_ID_RE.match(mid):
        raise ValueError("id 要是邮件 id（m 开头 24 位，用 mail.list / mail.search 查）")
    _gate(ctx, "mail.get", mid)
    m = store.get_msg(mid)
    if not m:
        return 404, {"ok": False, "msg": "邮件不在了"}
    amap = _acct_map()
    m, err = _ensure_body(m, amap.get(m["account"]))
    n = _int(args.get("max_chars"), 500, GET_TEXT_MAX, 20000)
    d = _detail(m, amap, n)
    store.audit(_who(ctx), "mail.get", [mid])
    out = {"id": mid, "account": d["account_name"], "account_address": d["account_user"],
           "from": _from_text(m), "to": d["to"], "cc": d["cc"], "date": d["date_text"], "subject": d["subject"],
           "text": d["text"], "truncated": d["text_truncated"],
           "attachments": [{"i": x["i"], "name": x["name"], "size": x["size"], "mime": x["mime"]} for x in d["atts"]],
           "url": "/?mode=mail&id=" + mid}
    if err:
        out["body_error"] = err
    return {"ok": True, "mail": out}


def trash_ask(args):
    """mail.trash 的 ask_if：cloud-mail 的信只能永久删除 -> 这一次 ask=delete（每次问用户）；其余 None（能撤销，按总开关）。"""
    m = store.get_msg(str(args.get("id") or ""))
    a = store.account(m["account"]) if m else None
    return "delete" if trash.is_permanent(a) else None


def cap_trash(args, ctx):
    """删一封邮件（2026-12-03）。IMAP：移到服务器垃圾箱，记操作记录，用户 7 天内能撤销；cloud-mail：永久删除，
    Agent 调时内核先问用户（ask_if），记录标「不能撤销」。读邮件的闸门同样管：没允许读邮件时只能删交给它的那封。"""
    mid = str(args.get("id") or "")
    if not store.MSG_ID_RE.match(mid):
        raise ValueError("id 要是邮件 id（m 开头 24 位，用 mail.list / mail.search 查）")
    _gate(ctx, "mail.trash", mid)
    m = store.get_msg(mid)
    if not m:
        return 404, {"ok": False, "msg": "邮件不在了（可能已经删除）"}
    a = store.account(m["account"])
    perm = trash.is_permanent(a)
    if perm and getattr(ctx, "agent", "") and not getattr(ctx, "confirmed", False):
        raise PermissionError("cloud-mail 没有垃圾箱，删除是永久的，要用户在工作台弹窗里确认")   # 第二道保险（内核 ask_if 已拦）
    try:
        out = trash.trash(mid, confirm_permanent=perm)
    except trash.TrashError as e:
        if e.code == 400:
            raise ValueError(e.msg)
        return e.code, {"ok": False, "msg": e.msg}
    store.audit(_who(ctx), "mail.trash", [mid])
    subj = out.get("subject") or "（无主题）"
    acct = out.get("account") or ""
    if out.get("undoable"):
        ctx.journal("mail", mid, name=subj, summary=("把邮件「%s」移到了垃圾箱（%s）" % (subj[:40], acct))[:120],
                    undo={"id": mid, "at": int(out["at"])}, url="/?mode=mail")
    else:
        ctx.journal("mail", mid, name=subj,
                    summary=("永久删除了邮件「%s」（%s）" % (subj[:40], acct) if out.get("permanent") else
                             "删除邮件「%s」：服务器上已经没有了，只移除了列表" % subj[:40])[:120], url="/?mode=mail",
                    reason="cloud-mail 没有垃圾箱，删除是永久的，撤销不了" if out.get("permanent") else "服务器上已经没有这封了")
    res = {"ok": True, "msg": out["msg"], "undoable": bool(out.get("undoable")), "permanent": bool(out.get("permanent"))}
    if out.get("undoable"):
        res["note"] = "已移到服务器的垃圾箱（不是永久删除），用户 7 天内能在首页「Agent 最近做了什么」撤销"
    return res


def undo_trash(entry, ctx):
    """撤销 mail.trash：从垃圾箱移回收件箱。已经移回 409，垃圾箱里找不到 / 账号删了 410，连不上服务器 502（可以再点）。"""
    u = entry.get("undo") or {}
    try:
        out = trash.untrash(str(u.get("id") or ""), at=u.get("at"))
    except trash.TrashError as e:
        if e.code in (404, 410):
            raise LookupError(e.msg)
        if e.code in (400, 409):
            raise ValueError(e.msg)
        return e.code, {"ok": False, "msg": e.msg}
    return {"ok": True, "msg": out["msg"]}


def data_mail(args, ctx):
    cnt = store.counts()
    rows = []
    for a in store.accounts():
        st = sync.status_of(a["id"])
        rows.append({"name": a.get("name"), "unread": (cnt.get(a["id"]) or {}).get("unread", 0),
                     "ok": not st.get("last_error"), "last_sync": int(st.get("last_ok") or 0)})
    return {"ok": True, "data": {"accounts": rows, "unread": sum(r["unread"] for r in rows)}}


# ---------------------------------------------------------------- 事件
EVENT_SCHEMA = {
    "id": {"type": "string", "required": True, "max": 32, "desc": "邮件 id"},
    "account": {"type": "string", "max": 20, "desc": "账号 id"},
    "account_name": {"type": "string", "max": 40, "desc": "账号显示名（如「Gmail 工作」）"},
    "account_address": {"type": "string", "max": 254, "desc": "收件的邮箱地址"},
    "from_addr": {"type": "string", "max": 254, "desc": "发件人邮箱地址"},
    "from_name": {"type": "string", "max": 120, "desc": "发件人名字"},
    "subject": {"type": "string", "max": 500, "desc": "主题"},
    "snippet": {"type": "string", "max": 200, "desc": "正文开头一段"},
    "has_att": {"type": "boolean", "desc": "有没有附件"},
    "date": {"type": "string", "max": 16, "desc": "时间（用户设备时区 YYYY-MM-DD HH:MM；没上报过时区 = 北京时间）"},
    "url": {"type": "string", "max": 80, "desc": "工作台里打开这封邮件的地址"},
}
EVENT_SAMPLE = {"id": "m0123456789abcdef0123456", "account": "a1b2c3d4", "account_name": "Gmail 工作",
                "account_address": "boss@gmail.com", "from_addr": "ceo@example.com", "from_name": "张三",
                "subject": "报价确认", "snippet": "李四您好，附件是本月报价…", "has_att": True,
                "date": "2026-12-01 09:30", "url": "/?mode=mail&id=m0123456789abcdef0123456"}


def _on_new(aid, ids, initial):
    if initial:
        return
    a = store.account(aid) or {}
    for mid in ids:
        m = store.get_msg(mid)
        if not m:
            continue
        payload = {"id": mid, "account": aid, "account_name": (a.get("name") or "")[:40],
                   "account_address": (a.get("user") or "")[:254], "from_addr": (m.get("from_addr") or "")[:254],
                   "from_name": (m.get("from_name") or "")[:120], "subject": (m.get("subject") or "")[:500],
                   "snippet": (m.get("snippet") or "")[:200], "has_att": bool(m.get("has_att")), "date": _bj(m["date"]),
                   "url": "/?mode=mail&id=" + mid}
        events.emit("pack:mail", "mail.received", payload, dedupe_key=mid,
                    event_id=events.event_digest("mail.received", mid))


# ---------------------------------------------------------------- 交给 Agent
def handoff_hook(conv, objects):
    if not objects:
        raise ValueError("请先选择邮件")
    if len(objects) > 5:
        raise ValueError("一次最多交 5 封邮件")
    amap = _acct_map()
    rows, msgs = [], []
    for o in objects:
        if o["type"] != "mail":
            raise ValueError("邮箱只能交邮件")
        m = store.get_msg(o["id"])
        if not m:
            raise ValueError("邮件不在了：%s" % (o.get("name") or o["id"]))
        m, _ = _ensure_body(m, amap.get(m["account"]))
        msgs.append(m)
        a = amap.get(m["account"]) or {}
        rows.append({"type": "mail", "id": m["id"], "name": (m.get("subject") or "（无主题）")[:120],
                     "summary": ("%s · %s · %s" % (_from_text(m), a.get("name") or "", _bj(m["date"])))[:500]})
    per = max(800, 6000 // len(msgs))
    lines = []
    for i, m in enumerate(msgs, 1):
        a = amap.get(m["account"]) or {}
        atts = [x.get("name") for x in (m.get("atts") or []) if not x.get("inline")]
        text = (m.get("text") or "").strip()
        lines += ["── 邮件 %d ──" % i, "发件人：%s" % _from_text(m), "收件人：%s" % (m.get("to_addr") or a.get("user") or ""),
                  "时间：%s（%s）· 账号：%s" % (_bj(m["date"]), _tzd(), a.get("name") or "")]
        if m.get("cc"):
            lines.append("抄送：%s" % m["cc"][:300])
        lines.append("主题：%s" % (m.get("subject") or "（无主题）"))
        if atts:
            lines.append("附件：%s（附件内容不随消息发送）" % "、".join(atts[:10]))
        lines += ["正文：", text[:per] + ("…（后面还有，用 mail.get 取全文）" if len(text) > per else ""), ""]
    lines.append("要全文用插件能力 mail.get {\"id\": \"<邮件 id>\"}（只能读交给你的这几封）。")
    lines.append(draftweb.HANDOFF_NOTE)

    def after(msg_id):
        for m in msgs:
            store.grant_handoff(m["id"], conv)
    return {"objects": rows, "extra": "\n".join(lines), "after": after}


# ---------------------------------------------------------------- 首页卡片、全局搜索
HOME_N = 5


def home_card():
    accts = store.accounts()
    if not accts:
        return {"type": "list", "items": [], "empty": "还没添加邮箱，点「添加」接入 Gmail / QQ / 163 等",
                "actions": [{"text": "添加邮箱", "url": "/?mode=mail&view=accounts"}]}
    amap = {a["id"]: a for a in accts}
    rows, _ = store.list_msgs(list(amap), "", True, None, None, HOME_N)
    total = sum(c["unread"] for c in store.counts().values())
    items = []
    for r in rows:
        a = amap.get(r["account"]) or {}
        who = r.get("from_name") or r.get("from_addr") or "未知发件人"
        pv = provider.BY_ID[provider.of(a)]
        items.append({"title": r.get("subject") or "（无主题）", "sub": "%s · %s" % (who, when_text(r["date"])),
                      "url": "/?mode=mail&id=" + r["id"], "badge": provider.short_name(a.get("name"), pv["id"]),   # 超过 8 字内核截断加「…」
                      "mark": {"text": pv["mark"], "color": pv["color"], "title": pv["label"]}})
    bad = [a for a in accts if a.get("enabled", True) and (sync.status_of(a["id"]).get("last_error"))]
    note = ("共 %d 封未读" % total) if total > HOME_N else ""
    if bad:
        note = ("%s 同步出错" % bad[0].get("name")) if len(bad) == 1 else ("%d 个账号同步出错" % len(bad))
    actions = [{"text": "收件箱", "url": "/?mode=mail"}]
    pend = drafts.counts()["agent_pending"]   # Agent 起草、等用户确认发送的回信
    if pend:
        note = ("%d 封 Agent 草稿待确认" % pend) + ("；" + note if note else "")
        actions.append({"text": "草稿 %d" % pend, "url": "/?mode=mail&box=drafts"})
    return {"type": "list", "items": items, "empty": "没有未读邮件", "note": note[:60], "actions": actions}


def search_mail(args, ctx):
    from wbcore import search as S
    words, limit = args["words"], args["limit"]
    amap = _acct_map()
    if not amap or S.expired(args):
        return {"items": [], "partial": S.expired(args)}
    rows, _ = store.list_msgs(list(amap), "", False, words, None, limit + 1, scan_max=3000)
    hits = []
    for r in rows:
        a = amap.get(r["account"]) or {}
        hits.append({"id": r["id"], "title": r.get("subject") or "（无主题）", "text": r.get("snippet") or "",
                     "hay": "%s %s" % (r.get("from_addr") or "", r.get("to_addr") or ""),
                     "sub": "邮箱 · %s · %s" % (a.get("name") or "", r.get("from_name") or r.get("from_addr") or ""),
                     "url": "/?mode=mail&id=" + r["id"], "time": int(r["date"] or 0)})
    return {"items": hits[:limit + 1], "more": len(hits) > limit}


def register(r):
    r.nav("mail", "/?mode=mail", "邮箱", "邮箱", order=36, icon="mail")
    r.page("mail", lambda q: views.mail_html(q.get("nid", ""), q.get("view", "")), "邮箱")
    for path in _STATIC:
        r.get(path, _static)
    r.get("/api/mail/list", api_list)
    r.get("/api/mail/get", api_get)
    r.get("/api/mail/body", api_body)
    r.get("/api/mail/att", api_att)
    r.get("/api/mail/accounts", api_accounts)
    r.get("/api/mail/status", api_status)
    r.post("/api/mail/account/save", api_save)
    r.post("/api/mail/account/delete", api_delete)
    r.post("/api/mail/account/test", api_test)
    r.post("/api/mail/sync", api_sync)
    r.post("/api/mail/read", api_read)
    r.post("/api/mail/trash", api_trash)
    r.post("/api/mail/untrash", api_untrash)
    r.post("/api/mail/settings", api_settings)
    r.post("/api/mail/oauth/start", api_oauth_start)
    r.post("/api/mail/oauth/check", api_oauth_check)
    r.get(oauth.CALLBACK_PATH, api_oauth_callback)
    r.refresh(sync.refresh, order=70)
    sync._listeners[:] = [_on_new, notify.on_new]   # 事件 mail.received；新邮件推到手机（2026-12-05）
    S = lambda mx, desc="": {"type": "string", "max": mx, "desc": desc}   # noqa: E731
    acct = S(254, "账号 id、显示名或邮箱地址，可省 = 全部账号")
    lim = {"type": "integer", "min": 1, "max": 50, "desc": "最多几封，默认 20"}
    r.capability("mail.accounts", cap_accounts, label="邮箱",
                 desc="列出已接入的邮箱账号（名字、地址、未读数、同步状态），不含邮件内容")
    r.capability("mail.list", cap_list, label="邮箱", timeout=10,
                 desc="列出最近的邮件（发件人、主题、摘要、时间，新的在前）；邮件是隐私，要用户在邮箱「设置」里允许 Agent 读取",
                 schema={"account": acct, "unread": {"type": "boolean", "desc": "只看未读"}, "limit": lim})
    r.capability("mail.search", cap_search, label="邮箱", timeout=10,
                 desc="按关键词搜邮件（主题、发件人、收件人、摘要；空格分隔=都要有）；要用户允许 Agent 读取邮件",
                 schema={"q": dict(S(200, "关键词"), required=True), "account": acct,
                         "unread": {"type": "boolean", "desc": "只看未读"}, "limit": lim})
    r.capability("mail.get", cap_get, label="邮箱", timeout=45,
                 desc="读一封邮件的全文（纯文字）和附件列表；用户交给你的那封总能读，其余要用户允许 Agent 读取邮件",
                 schema={"id": dict(S(32, "邮件 id（mail.list / mail.search 返回的 id）"), required=True),
                         "max_chars": {"type": "integer", "min": 500, "max": GET_TEXT_MAX, "desc": "正文最多几个字，默认 20000"}})
    r.capability("mail.trash", cap_trash, mode="write", label="邮箱", timeout=60, undo=undo_trash, ask_if=trash_ask,
                 desc="删除一封邮件：Gmail / QQ / 163 等 IMAP 邮箱是移到服务器的垃圾箱（不是永久删除，用户能在首页撤销）；"
                      "cloud-mail 没有垃圾箱，是永久删除，每次都要用户在弹窗里确认。用户让你删时才用；"
                      "要能读这封（交给你的，或用户允许读邮件）",
                 schema={"id": dict(S(32, "邮件 id（mail.list / mail.search 返回的 id，m 开头）"), required=True)})
    r.capability("data.mail", data_mail, label="邮箱", desc="邮箱摘要：各账号未读数和同步是否正常（不含邮件内容），只读")
    r.event("mail.received", schema=EVENT_SCHEMA, label="邮箱", sample=EVENT_SAMPLE,
            desc="收到新邮件（每个账号首次同步回填的旧邮件不算）；可以配「发件人包含 xx → 手机通知」")
    r.handoff(handoff_hook)
    from wbcore import search as _search   # 全局搜索：包停用就不参与
    r.capability("search.source.mail", search_mail, label="邮件", agent=False, meta={"order": 75},
                 schema=_search.SOURCE_SCHEMA, desc="全局搜索提供者：邮箱（主题、发件人、摘要）")
    draftweb.register(r)   # 回信草稿：浏览器接口（含唯一的发送入口）、能力 mail.draft_save / mail.drafts
    r.home("card", key="unread", title="未读邮件", data=home_card, url="/?mode=mail", link="收件箱", icon="mail",
           order=36, live=("mail", "mail_draft"))


from wbcore import chat as chat_mod  # noqa: E402
from wbcore import legal  # noqa: E402
from wbcore.plugins import events  # noqa: E402
from wbcore.util import same_origin, when_text  # noqa: E402
