# -*- coding: utf-8 -*-
"""公开的应用说明 / 隐私政策 / 服务条款页（不需要登录）。

用途：Google OAuth 同意屏幕发布为「正式版」时，品牌页要求填应用首页和隐私政策链接，
且必须能公开访问。这三页只放说明文字，不读任何用户数据。

每个部署者有自己的公开页（2026-12-02）：读 `data/public_info.json` 里部署者填的「应用名」和「联系邮箱」
（邮箱插件的 Google 登录配置向导第②步 / `POST /api/mail/settings {public_app_name, public_contact}` 写入），
没填就用通用文字。不写死任何人的信息。
"""
import html as _html
import re
import threading

from wbcore.config import state_path
from wbcore.util import atomic_write_json, esc_attr, read_json_cached

APP_NAME_MAX = 40
CONTACT_MAX = 254
DEFAULT_NAME = "自部署工作台"
EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+\Z")
_lock = threading.Lock()


def _path():
    return state_path("data", "public_info.json")


def info():
    """{"app_name", "contact_email"}：部署者填的，没填是空字符串。"""
    d = read_json_cached(_path(), {}) or {}
    if not isinstance(d, dict):
        d = {}
    name = d.get("app_name") if isinstance(d.get("app_name"), str) else ""
    mail = d.get("contact_email") if isinstance(d.get("contact_email"), str) else ""
    return {"app_name": name[:APP_NAME_MAX], "contact_email": mail if EMAIL_RE.match(mail or "") else ""}


def clean_name(v):
    if not isinstance(v, str):
        raise ValueError("应用名要是文字")
    v = re.sub(r"[\x00-\x1f\x7f<>]", "", v).strip()
    if len(v) > APP_NAME_MAX:
        raise ValueError("应用名最多 %d 个字" % APP_NAME_MAX)
    return v


def clean_email(v):
    if not isinstance(v, str):
        raise ValueError("联系邮箱格式不对")
    v = v.strip()
    if v and (len(v) > CONTACT_MAX or not EMAIL_RE.match(v)):
        raise ValueError("联系邮箱格式不对，如 name@example.com（可以留空）")
    return v


def save_info(app_name=None, contact_email=None):
    """None = 不改；空字符串 = 清掉（公开页回到通用文字）。不合格 raise ValueError（人话）。"""
    patch = {}
    if app_name is not None:
        patch["app_name"] = clean_name(app_name)
    if contact_email is not None:
        patch["contact_email"] = clean_email(contact_email)
    with _lock:
        cur = info()
        cur.update(patch)
        atomic_write_json(_path(), cur, mode=0o600, makedirs=True)
    return info()


_CSS = ("body{margin:0;font:16px/1.75 -apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;"
        "color:#1f2933;background:#f6f8f7}main{max-width:760px;margin:0 auto;padding:40px 22px 64px}"
        "h1{font-size:26px;margin:0 0 6px}h2{font-size:18px;margin:28px 0 6px}p,li{color:#334155}"
        "nav{margin:0 0 26px;font-size:14px}nav a{color:#0f766e;margin-right:16px;text-decoration:none}"
        ".muted{color:#64748b;font-size:13px}")

_NAV = '<nav><a href="/about">应用说明</a><a href="/privacy">隐私政策</a><a href="/terms">服务条款</a><a href="/">登录</a></nav>'


def _contact_html(mail):
    if mail:
        return '请发邮件到 <a href="mailto:%s">%s</a>' % (esc_attr(mail), _html.escape(mail))
    return "请联系部署者本人"


def _pages(name, mail):
    n = _html.escape(name)
    contact = _contact_html(mail)
    return {
        "/about": ("应用说明", """
<p>「%(n)s」是一个自部署的个人工作台，由部署者自己在自己的服务器上运行，只供部署者本人（及其授权的少数人）登录使用，不对公众提供注册。</p>
<h2>主要功能</h2>
<ul><li>Agent 聊天中枢、日历待办、思维导图、播放器、工作记录等个人工具。</li>
<li>邮箱插件：把用户自己的多个邮箱（含多个 Gmail）汇总到一个收件箱里阅读、搜索。</li></ul>
<h2>Google 账号的使用</h2>
<p>用户在邮箱插件里点「用 Google 登录」后，工作台通过 Google OAuth 获得该 Gmail 的 IMAP 访问授权（<code>https://mail.google.com/</code>），用来同步收件箱邮件，在本工作台内显示和搜索。详见<a href="/privacy">隐私政策</a>。</p>
<h2>联系</h2>
<p>%(c)s。</p>
""" % {"n": n, "c": contact}),
        "/privacy": ("隐私政策", """
<p>本政策说明「%(n)s」（一个自部署工作台）如何处理通过 Google 登录获得的数据。</p>
<h2>收集哪些数据</h2>
<ul><li>你授权的 Gmail 邮箱地址（来自 Google 返回的身份信息）。</li>
<li>该邮箱收件箱中的邮件内容和元数据（发件人、主题、时间、正文、附件信息），通过 IMAP 读取。</li>
<li>Google 颁发的访问令牌和刷新令牌。</li></ul>
<h2>如何使用</h2>
<p>只用于在本工作台内向你本人显示、搜索、整理你自己的邮件。不用于广告，不出售，不用于训练通用 AI 模型，不提供给任何第三方。只有在你本人在设置里打开「允许 Agent 和插件读取邮件」后，你自己配置的 Agent 才能读取邮件。</p>
<p>本应用使用和转移从 Google API 获得的信息，遵守 <a href="https://developers.google.com/terms/api-services-user-data-policy">Google API Services User Data Policy</a>，包括其中的 Limited Use（有限使用）要求。</p>
<h2>存储与安全</h2>
<p>数据只存在部署者自己的服务器上。令牌存放在权限为 600 的密钥文件里，不在页面上回显。访问工作台需要登录。</p>
<h2>删除与撤销</h2>
<p>在工作台里删除邮箱账号，会同时删除该账号的本地邮件缓存，并向 Google 撤销令牌。你也可以随时在 <a href="https://myaccount.google.com/permissions">Google 账号 → 第三方访问权限</a> 里撤销授权。</p>
<h2>联系</h2>
<p>本工作台由部署者个人运营，如有疑问%(c)s。</p>
""" % {"n": n, "c": contact}),
        "/terms": ("服务条款", """
<p>「%(n)s」是部署者自用的工作台，不对公众提供服务。</p>
<ul><li>只有部署者授权的用户可以登录使用。</li>
<li>软件按现状提供，不保证不间断或无错误。</li>
<li>你对自己连接的账号和其中的数据负责；可随时删除账号或在 Google 端撤销授权。</li>
<li>数据处理方式见<a href="/privacy">隐私政策</a>。</li>
<li>联系：%(c)s。</li></ul>
""" % {"n": n, "c": contact}),
    }


PATHS = ("/about", "/privacy", "/terms")


def page(path):
    """返回公开页 HTML；不是这三个地址返回 None。"""
    if path not in PATHS:
        return None
    inf = info()
    name = inf["app_name"] or DEFAULT_NAME
    title, body = _pages(name, inf["contact_email"])[path]
    # <meta name="wb-public">：邮箱「检查配置」从服务器按公网地址取这几页时，用它认出是本工作台的公开页（不是登录页 / 别人的页）
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta name="wb-public" content="%s">'
            '<title>%s · %s</title><style>%s</style></head><body><main>%s<h1>%s</h1>'
            '<p class="muted">%s · 更新于 2026-12-02</p>%s</main></body></html>') % (
        path[1:], title, _html.escape(name), _CSS, _NAV, title, _html.escape(name), body)
