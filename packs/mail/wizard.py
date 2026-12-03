"""「Google 登录配置向导」的后端（2026-12-02）：按当前访问地址算出 Google Cloud 里要填的值，「检查配置」逐项体检。

向导五步（页面在 static/mail.js 的「配置向导」弹窗）：① 新建项目 ② 品牌（应用名、支持邮箱、首页 / 隐私政策 / 服务条款链接、
已获授权的网域）③ 受众群体（外部 + 发布应用 = 正式版）④ 客户端（Web 应用 + 重定向 URI）⑤ 回来填 ID 和密钥。
每步直达 Google Cloud 控制台对应页面（CONSOLE 常量）。

site_values(h)：按当前请求推导的外部地址（oauth.external_base：X-Forwarded-* / CF-Visitor / Host）给出
首页 / 隐私政策 / 服务条款 / 回调地址、「已获授权的网域」（顶级可注册域，小型公共后缀表处理 com.cn、co.uk 这类），
IP / localhost / 内网名 / 临时隧道给警告；以及公开页的应用名和联系邮箱（wbcore/legal.py）。

check(h)：逐项检查并给中文结论和修复提示（level = ok / warn / bad / info）：
  address  当前地址是不是 https 公网地址
  pages    /about、/privacy 能不能从服务器按公网地址免登录取到（短超时、认环境代理、不跟重定向、不带 cookie；失败只算警告）
  client   客户端 ID 格式
  secret   客户端密钥是否已保存
  google   拿 ID + 密钥 + 一个假授权码请求 Google token 端点：invalid_client = ID 或密钥错，invalid_grant = ID 和密钥对
  login    有没有 Gmail 已经用 Google 登录并成功同步过
绝不把客户端密钥放进返回值、异常文字或日志：Google 的回应只取 error 字段的固定几个值。
"""
import ipaddress
import threading
import urllib.error
import urllib.parse
import urllib.request

from packs.mail import oauth, store, sync
from packs.mail.sources import SourceError

# Google Cloud 控制台里配置向导要用的页面（以后 Google 改地址只改这里）
CONSOLE = {
    "project": "https://console.cloud.google.com/projectcreate",
    "branding": "https://console.cloud.google.com/auth/branding",
    "audience": "https://console.cloud.google.com/auth/audience",
    "client": "https://console.cloud.google.com/auth/clients/create",
}
CHECK_TIMEOUT = 6           # 「检查配置」里每个联网检查的超时（秒）
CHECK_PAGE_MAX = 64 * 1024  # 取公开页最多读多少
CHECK_FAKE_CODE = "wb-config-check-not-a-real-code"

# 小型公共后缀表（只放常见的二级后缀）：host 以这些结尾时「顶级可注册域」要多带一级。
# 不是完整的 Public Suffix List：没收录的按「最后两级」算，向导里会提示「按 Google 提示改」。
PUBLIC_SUFFIX2 = frozenset("""
com.cn net.cn org.cn gov.cn edu.cn ac.cn mil.cn bj.cn sh.cn gd.cn zj.cn js.cn
com.hk net.hk org.hk edu.hk gov.hk idv.hk com.tw net.tw org.tw edu.tw gov.tw idv.tw com.mo
co.uk org.uk me.uk ltd.uk plc.uk net.uk ac.uk gov.uk sch.uk
co.jp ne.jp or.jp ac.jp go.jp ad.jp ed.jp gr.jp
co.kr or.kr ne.kr re.kr go.kr ac.kr
com.au net.au org.au edu.au gov.au id.au asn.au co.nz net.nz org.nz ac.nz govt.nz geek.nz
com.sg net.sg org.sg edu.sg gov.sg com.my net.my org.my edu.my
co.in net.in org.in firm.in gen.in ind.in ac.in edu.in gov.in
co.id or.id web.id ac.id go.id co.th in.th ac.th or.th com.ph net.ph org.ph com.vn net.vn org.vn edu.vn
com.br net.br org.br gov.br com.mx org.mx gob.mx com.ar org.ar gob.ar com.co com.pe com.tr org.tr net.tr gen.tr
com.ru org.ru net.ru com.ua org.ua co.il org.il ac.il co.za org.za web.za com.eg com.sa com.pk
eu.org
github.io gitlab.io pages.dev workers.dev vercel.app netlify.app herokuapp.com onrender.com fly.dev
web.app firebaseapp.com appspot.com azurewebsites.net cloudfront.net
trycloudflare.com ngrok.io ngrok-free.app ngrok.app loca.lt ts.net duckdns.org ddns.net no-ip.org
""".split())
# 每次启动地址都会变的临时隧道：能用来试，但正式用要换成固定域名
TEMP_SUFFIX = ("trycloudflare.com", "ngrok.io", "ngrok-free.app", "ngrok.app", "loca.lt")
LOCAL_TLDS = ("local", "localhost", "lan", "home", "internal", "intranet", "corp", "private", "test", "invalid",
              "example", "localdomain", "arpa")


# ---------------------------------------------------------------- 顶级可注册域（「已获授权的网域」）
def _is_ip(host):
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def registrable_domain(host):
    """host -> (顶级可注册域, 警告)。IP / localhost / 内网名 / 单级名返回 ("", 警告)。"""
    host = str(host or "").strip().lower().rstrip(".")
    if host.startswith("["):
        host = host[1:].split("]")[0]
    elif host.count(":") == 1:      # 带端口的 host:port
        host = host.split(":")[0]
    if not host:
        return "", "推不出当前地址的主机名"
    if _is_ip(host):
        return "", "当前是用 IP 地址打开的：Google 不接受 IP 作为授权网域和回调地址，要给工作台配一个域名（如 cloudflared 隧道的域名）"
    labels = host.split(".")
    if host == "localhost" or labels[-1] in LOCAL_TLDS:
        return "", "当前是本机 / 内网地址（%s）：Google 访问不到，也不接受它作为授权网域，要用 https 公网域名打开工作台" % host
    if len(labels) < 2:
        return "", "当前主机名「%s」不是完整域名：要用 https 公网域名打开工作台" % host
    last2 = ".".join(labels[-2:])
    if last2 in PUBLIC_SUFFIX2:
        if len(labels) < 3:
            return "", "「%s」本身是公共后缀，不能当授权网域" % host
        dom = ".".join(labels[-3:])
    else:
        dom = last2
    warn = ""
    if any(host == s or host.endswith("." + s) for s in TEMP_SUFFIX):
        warn = "这是临时隧道域名，重启后地址会变，每次都要回 Google Cloud 改：正式用请换成固定域名"
    return dom, warn


def _host_of(base):
    return (urllib.parse.urlsplit(base).hostname or "") if base else ""


def address_level(base):
    """(level, 结论, 修复提示)：当前地址是不是 https 公网地址。"""
    if not base:
        return "bad", "推不出工作台的外部地址（Host 头不对）", "检查反向代理是否转发了 Host / X-Forwarded-Host"
    host = _host_of(base)
    https = base.startswith("https://")
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost"):
        return ("warn", "当前是本机地址 %s：只能在这台电脑上自己试，正式用要 https 公网域名" % base,
                "用 cloudflared / 反向代理给工作台配一个 https 域名，再用那个地址打开工作台重新走向导")
    dom, warn = registrable_domain(host)
    if not dom:
        return "bad", warn, "用 https 公网域名（如 https://wb.example.com）打开工作台，再回来检查"
    if not https:
        return ("bad", "当前地址是 http（%s）：Google 不接受 http 的回调地址" % base,
                "用 https 地址打开工作台（cloudflared 隧道默认就是 https），再回来检查")
    if warn:
        return "warn", "%s 是 https 公网地址，但%s" % (base, warn), "换成固定域名后，回 Google Cloud 改授权网域和重定向 URI"
    return "ok", "%s 是 https 公网地址" % base, ""


# ---------------------------------------------------------------- 向导里要填的值
def site_values(h):
    from wbcore import legal
    base = oauth.external_base(h)
    host = _host_of(base)
    dom, dwarn = registrable_domain(host) if base else ("", "推不出当前地址")
    lv, why, _fix = address_level(base)
    inf = legal.info()
    return {"base": base,
            "home_url": base + "/about" if base else "", "privacy_url": base + "/privacy" if base else "",
            "terms_url": base + "/terms" if base else "", "redirect_uri": (base + oauth.CALLBACK_PATH) if base else "",
            "domain": dom, "domain_warn": dwarn, "public_ok": lv == "ok", "public_warn": "" if lv == "ok" else why,
            "app_name": inf["app_name"], "contact_email": inf["contact_email"], "default_app_name": legal.DEFAULT_NAME,
            "console": dict(CONSOLE)}


# ---------------------------------------------------------------- 检查配置
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect blocked", headers, fp)


# 认环境变量里的代理；不跟重定向；不带任何 cookie
_page_opener = urllib.request.build_opener(_NoRedirect)


def fetch_page(url):
    """免登录取一页：(状态码, 是不是本工作台的公开页)。连不上 raise OSError / URLError。"""
    req = urllib.request.Request(url, headers={"User-Agent": "wb-config-check/1", "Accept": "text/html"})
    try:
        with _page_opener.open(req, timeout=CHECK_TIMEOUT) as r:
            raw = r.read(CHECK_PAGE_MAX)
            code = r.status
    except urllib.error.HTTPError as e:
        return e.code, False
    return code, b'name="wb-public"' in raw


def check_pages(base):
    """(level, 结论, 修复提示)：/about、/privacy 从服务器按公网地址免登录访问。失败只算警告。"""
    bad = []
    for path in ("/about", "/privacy"):
        url = base + path
        try:
            code, mine = fetch_page(url)
        except Exception as e:   # 网络错误：只给种类，不给细节
            reason = getattr(e, "reason", e)
            kind = "超时" if "timed out" in str(reason).lower() or isinstance(reason, TimeoutError) else "连不上"
            bad.append("%s %s" % (path, kind))
            continue
        if code in (301, 302, 303, 307, 308, 401, 403):
            bad.append("%s 要登录或被重定向（HTTP %d）" % (path, code))
        elif code != 200:
            bad.append("%s 打不开（HTTP %d）" % (path, code))
        elif not mine:
            bad.append("%s 打开的不是本工作台的公开页" % path)
    if not bad:
        return "ok", "%s/about 和 /privacy 免登录能打开" % base, ""
    return ("warn", "从服务器按公网地址取公开页没成功：" + "；".join(bad),
            "用手机流量（不连家里 Wi-Fi）打开 %s/privacy 看能不能直接看到「隐私政策」。能看到就可以忽略这条"
            "（有的网络服务器访问不了自己的公网地址）；看不到就检查 cloudflared / 反向代理有没有把 /about、/privacy、/terms 转给工作台、"
            "有没有在前面加访问认证" % base)


def check_google(redirect=""):
    """(level, 结论, 修复提示)：拿 ID + 密钥 + 假授权码请求 token 端点。只看 error 字段。"""
    fields = {"grant_type": "authorization_code", "code": CHECK_FAKE_CODE, "client_id": oauth.client_id(),
              "client_secret": oauth.client_secret(), "redirect_uri": redirect or "https://localhost/wb-config-check"}
    try:
        st, d = oauth._post_form(oauth.TOKEN_URL, fields, timeout=CHECK_TIMEOUT)
    except SourceError as e:
        return ("warn", "连不上 Google（%s），没法验证客户端 ID 和密钥" % ("超时" if e.kind == "timeout" else "网络不通"),
                "服务器要能访问 oauth2.googleapis.com:443；国内服务器在环境变量里配 HTTPS_PROXY 后重启工作台")
    err = str(d.get("error") or "")
    if err == "invalid_grant":
        return "ok", "Google 认这个客户端：客户端 ID 和密钥是对的", ""
    if err in ("invalid_client", "unauthorized_client"):
        return ("bad", "Google 不认这个客户端：客户端 ID 或密钥不对（或客户端已被删除）",
                "回 Google Cloud「客户端」打开这个客户端，把客户端 ID 和密钥重新复制过来（密钥只在创建时显示，看不到就「添加密钥」新建一个）")
    if err == "redirect_uri_mismatch":
        return ("warn", "客户端 ID 和密钥是对的，但当前回调地址没登记在这个客户端上",
                "第④步：把向导里的重定向 URI 原样加到客户端的「已获授权的重定向 URI」，保存后等几分钟生效")
    if st == 200:
        return "warn", "Google 的回应不正常（假授权码居然通过了），请重试", ""
    return ("warn", "Google 回了没见过的结果（%s），没法确定 ID 和密钥对不对" % ((err[:40] or "HTTP %d" % st)),
            "过一会儿再点「检查配置」；一直这样就直接去添加 Gmail 试一次")


def check_login():
    accts = [a for a in store.accounts() if a.get("auth") == "oauth"]
    if not accts:
        return "info", "还没有 Gmail 用 Google 登录过", "配好后到「账号 → 添加邮箱 → Gmail → 用 Google 登录」"
    ok = [a for a in accts if store.get_oauth(a["id"]).get("refresh_token") and sync.status_of(a["id"]).get("last_ok")]
    if ok:
        return "ok", "已有 %d 个 Gmail 用 Google 登录并同步成功（共 %d 个）" % (len(ok), len(accts)), ""
    return ("warn", "有 %d 个 Gmail 用 Google 登录过，但还没成功同步" % len(accts),
            "到「账号」看每个账号的提示；显示「需要重新登录」就点「重新登录」")


TITLES = {"address": "当前地址", "pages": "公开页（首页 / 隐私政策）", "client": "客户端 ID", "secret": "客户端密钥",
          "google": "Google 验证客户端", "login": "Gmail 登录"}


def check(h):
    """逐项检查，返回 {"items": [{id, title, level, msg, fix}], "summary", "ok"}。不含任何密钥。"""
    base = oauth.external_base(h)
    out = {}
    out["address"] = address_level(base)
    cid, has_sec = oauth.client_id(), bool(oauth.client_secret())
    if not cid:
        out["client"] = ("bad", "还没填客户端 ID", "第④步创建客户端后，把「客户端 ID」复制到第⑤步")
    elif not oauth.CLIENT_ID_RE.match(cid):
        out["client"] = ("bad", "客户端 ID 格式不对", "应该形如 1234567890-abc123.apps.googleusercontent.com")
    else:
        out["client"] = ("ok", "格式正确（…%s）" % cid[-34:], "")
    out["secret"] = (("ok", "已保存在服务器上（不回显）", "") if has_sec else
                     ("bad", "还没保存客户端密钥", "第④步创建客户端时显示的密钥（GOCSPX- 开头）填到第⑤步"))
    jobs = {}
    if out["address"][0] == "ok" or (out["address"][0] == "warn" and base.startswith("https://")
                                     and not _is_ip(_host_of(base)) and _host_of(base) != "localhost"):
        jobs["pages"] = lambda: check_pages(base)
    else:
        out["pages"] = ("warn", "跳过：当前不是 https 公网地址，Google 访问不到公开页", "先用 https 公网域名打开工作台")
    if out["client"][0] == "ok" and has_sec:
        jobs["google"] = lambda: check_google((base + oauth.CALLBACK_PATH) if base else "")
    else:
        out["google"] = ("info", "跳过：先填好客户端 ID 和密钥", "")
    res = {}

    def run(k, fn):
        try:
            res[k] = fn()
        except Exception as e:   # 兜底：只给种类
            res[k] = ("warn", "检查出错（%s）" % type(e).__name__, "稍后再试")
    ts = [threading.Thread(target=run, args=(k, fn), daemon=True, name="mail-check-" + k) for k, fn in jobs.items()]
    for t in ts:
        t.start()
    for t in ts:
        t.join(CHECK_TIMEOUT * 2 + 2)
    for k in jobs:
        out[k] = res.get(k) or ("warn", "检查超时", "稍后再试")
    out["login"] = check_login()
    items = []
    for k in ("address", "pages", "client", "secret", "google", "login"):
        lv, msg, fix = out[k]
        items.append({"id": k, "title": TITLES[k], "level": lv, "msg": msg, "fix": fix})
    nbad = sum(1 for i in items if i["level"] == "bad")
    nwarn = sum(1 for i in items if i["level"] == "warn")
    if nbad:
        summary = "还有 %d 项要改%s" % (nbad, "，另有 %d 项提醒" % nwarn if nwarn else "")
    elif nwarn:
        summary = "可以用了，有 %d 项提醒看一下" % nwarn
    else:
        summary = "全部通过，可以去添加 Gmail 了"
    return {"items": items, "summary": summary, "ok": nbad == 0}
