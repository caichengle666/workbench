"""PWA、公共资源外置与缓存、图标、导航、主题。

从 app.py 拆出的内核模块。
"""
import gzip
import zlib
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone
from webui import (UI_CSS, TOP_JS, NEWS_POP, HOME_JS, CAL_JS, AG_JS, CONNECT_JS, SETTINGS_JS, NAVIDROME_SETTINGS_JS)  # noqa: E402  前端常量


from wbcore.config import APP_SHORT, APP_TITLE, app_short, app_title  # noqa: E402  导入时就要用（PWA_HEAD）
from wbcore.util import esc, esc_attr, ICON_V  # noqa: E402


# ---- PWA：加到主屏幕后全屏打开；sw 只管离线兜底，接口和页面一律走网络 ----
def pwa_manifest():
    """manifest.webmanifest：名字跟 workbench.json，快捷方式 = Agent 聊天 + 已启用插件包标了 shortcut 的页面。"""
    sc = [{"name": "Agent 聊天", "url": "/?mode=agent"}] + [{"name": p["title"], "url": "/?mode=" + p["mode"]}
                                                          for p in ext.items("page") if p.get("shortcut")]
    return json.dumps({
        "name": app_title(), "short_name": app_short(), "id": "/", "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": "#f4f6f9", "theme_color": "#0f766e", "lang": "zh-CN",
        "icons": [{"src": "/static/icon-192.png?v=" + ICON_V, "sizes": "192x192", "type": "image/png"},
                  {"src": "/static/icon-512.png?v=" + ICON_V, "sizes": "512x512", "type": "image/png"},
                  {"src": "/static/icon-maskable-512.png?v=" + ICON_V, "sizes": "512x512", "type": "image/png", "purpose": "maskable"}],
        "shortcuts": [dict(x, icons=[{"src": "/static/icon-192.png?v=" + ICON_V, "sizes": "192x192"}]) for x in sc],
    }, ensure_ascii=False)
PWA_SW = """const OFF='<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>离线</title><body style="font:15px -apple-system,sans-serif;display:grid;place-items:center;height:100vh;margin:0;color:#64748b;background:#f4f6f9"><div style="text-align:center"><img src="/static/icon-192.png?v=20261207logo" width=64 style="border-radius:14px"><p>连不上工作台，检查网络后下拉刷新</p></div>';
self.addEventListener('install',e=>{self.skipWaiting();e.waitUntil(caches.open('wbp-v1').then(c=>c.addAll(['/static/icon-192.png'])))});
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',e=>{if(e.request.mode!=='navigate'||e.request.destination!=='document')return;e.respondWith(fetch(e.request).catch(()=>new Response(OFF,{headers:{'Content-Type':'text/html; charset=utf-8'}})))});
self.addEventListener('push',e=>{let d={};try{d=e.data?e.data.json():{}}catch(x){d={body:e.data?e.data.text():''}}
const n=self.registration.showNotification(d.title||'工作台',{body:d.body||'',tag:d.tag||'wb',renotify:true,icon:'/static/icon-192.png?v=20261207logo',badge:'/static/icon-192.png?v=20261207logo',timestamp:(d.ts||0)*1000||Date.now(),data:{url:(typeof d.url==='string'&&d.url.charAt(0)==='/')?d.url:'/'}});
const b=(self.navigator&&self.navigator.setAppBadge)?self.navigator.setAppBadge().catch(()=>{}):Promise.resolve();
e.waitUntil(Promise.all([n,b]))});
self.addEventListener('notificationclick',e=>{e.notification.close();const url=new URL((e.notification.data&&e.notification.data.url)||'/',self.location.origin).href;
/* 只认顶层窗口（2026-12-01）：matchAll 也会列出页面里的同源 iframe（Agent 聊天、播放器外壳里的工作台页），导航它们会出现「页中页」。
   先发消息让顶层页面自己换页（播放器外壳在里层 iframe 换，音乐不断），1.2 秒没回应（旧页面）再整页导航。 */
const ask=(c)=>new Promise(r=>{let done=false;const ch=new MessageChannel();ch.port1.onmessage=()=>{done=true;r(true)};try{c.postMessage({wb:'notify-open',url:url},[ch.port2])}catch(x){r(false);return}setTimeout(()=>{if(!done)r(false)},1200)});
e.waitUntil(self.clients.matchAll({type:'window',includeUncontrolled:true}).then(cs=>{const tops=cs.filter(x=>x.url.indexOf(self.location.origin)===0&&x.frameType!=='nested'&&'focus' in x);
const c=tops.find(x=>x.focused)||tops.find(x=>x.visibilityState==='visible')||tops[0];
if(!c)return self.clients.openWindow(url);
return c.focus().catch(()=>c).then(w=>{const t=w||c;return ask(t).then(ok=>{if(ok)return;return (t.navigate?t.navigate(url):Promise.reject()).catch(()=>self.clients.openWindow(url))})})}))});
self.addEventListener('pushsubscriptionchange',e=>{const old=e.oldSubscription;const key=old&&old.options&&old.options.applicationServerKey;
e.waitUntil((key?self.registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key}):Promise.reject()).then(s=>fetch('/api/push/subscribe',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-WB':'1'},body:JSON.stringify({subscription:s.toJSON(),old_endpoint:old?old.endpoint:''})})).catch(()=>{}))});
""".replace("?v=20261207logo", "?v=" + ICON_V)
# ---- 公共资源外置：页面里固定不变的 <style>/<script> 抽成按内容哈希命名的文件 ----
# 浏览器缓存一年（内容一变哈希就变，不会吃旧缓存），切页只下页面本身那几 KB。
# 只处理源码里写死的常量（ext_assets 的调用方），带用户数据的内联脚本一律不动。
# 出任何问题都退回原样内联；WB_INLINE_ASSETS=1 可整个关掉。
_ASSETS = {}            # "/assets/名字.哈希.css|js" -> (Content-Type, bytes)
_ASSETS_LOCK = threading.Lock()
_ASSETS_MAX = 300       # 防止异常情况下无限注册
_EXT_MEMO = {}
_ASSET_BLOCK_RE = re.compile(r"<(style|script)>(.*?)</\1>", re.S)
INLINE_ASSETS = os.environ.get("WB_INLINE_ASSETS", "") == "1"


def asset_path(name, ext, text):
    """登记一份资源，返回它的地址；登记不了返回 None（调用方退回内联）。"""
    data = text.encode("utf-8")
    h = hashlib.sha1(data).hexdigest()[:12]
    path = "/assets/%s.%s.%s" % (re.sub(r"[^a-z0-9-]", "", name.lower())[:40] or "x", h, ext)
    ctype = "text/css; charset=utf-8" if ext == "css" else "text/javascript; charset=utf-8"
    with _ASSETS_LOCK:
        if path not in _ASSETS:
            if len(_ASSETS) >= _ASSETS_MAX:
                return None
            _ASSETS[path] = (ctype, data)
    return path


def ext_assets(name, html):
    """把一段固定 HTML 里不带属性的 <style>/<script> 换成外链（顺序、执行时机不变：
    同步 <script src> 和内联一样按位置执行）；其他标记原样保留。"""
    if INLINE_ASSETS or not html:
        return html
    key = (name, len(html), hash(html))
    hit = _EXT_MEMO.get(key)
    if hit is not None:
        return hit
    try:
        n = [0]

        def one(m):
            tag, body = m.group(1), m.group(2)
            if not body.strip():
                return m.group(0)
            n[0] += 1
            path = asset_path("%s-%d" % (name, n[0]), "css" if tag == "style" else "js", body)
            if not path:
                return m.group(0)
            return '<link rel="stylesheet" href="%s">' % path if tag == "style" else '<script src="%s"></script>' % path
        out = _ASSET_BLOCK_RE.sub(one, html)
    except Exception:
        out = html
    if len(_EXT_MEMO) > 64:
        _EXT_MEMO.clear()
    _EXT_MEMO[key] = out
    return out


def ui_css_link():
    return ext_assets("ui", "<style>" + UI_CSS + "</style>")


def prime_assets():
    """启动时把所有常量资源先登记好：服务重启后，还开着的旧页面再来要这些文件也不会 404。"""
    for name, html in (("ui", "<style>" + UI_CSS + "</style>"), ("top", TOP_JS), ("pop", NEWS_POP), ("home", HOME_JS),
                       ("cal", CAL_JS), ("ag", AG_JS), ("connect", "<script>" + CONNECT_JS + "</script>"),
                       ("settings", "<script>" + SETTINGS_JS + "</script><script>" + NAVIDROME_SETTINGS_JS + "</script>")):
        ext_assets(name, html)
    for it in ext.items("asset", all_packs=True):   # 插件包的前端资源（没启用的也登记，切换时旧页面不 404）
        ext_assets(it["name"], it["html"])
    try:
        with open(os.path.join(BASE, "chat.html"), encoding="utf-8") as f:
            ext_assets("chat", f.read().replace("?v=20261207logo", "?v=" + ICON_V))
    except Exception:
        pass


_GZ_CACHE = {}
WB_POP_TAG = '<script src="/static/wb-pop.js?v=20261123p1"></script>'   # 改 static/wb-pop.js 记得改这里和 chat.html 的 ?v=
# 「交给 Agent」通用弹窗（2026-11-27）。改 static/wb-handoff.js 记得同步这里和 pluginui.SDK_JS 里的 ?v=
WB_COMMON_VER = "20261206tz1"   # 改 static/wb-common.js 记得改这里（pluginui.SDK_JS 的 CV 同步）
WB_COMMON_TAG = '<script src="/static/wb-common.js?v=' + WB_COMMON_VER + '"></script>'   # 前端公共库 WBC，外壳 head 同步加载（2026-12-02 起播放器宿主页也加载：实时更新的唯一连接在顶层）
WB_HANDOFF_VER = "20261202h5"
WB_HANDOFF_TAG = '<script src="/static/wb-handoff.js?v=' + WB_HANDOFF_VER + '" defer></script>'
# 全局搜索（2026-11-30，wbcore/search.py）：顶栏按钮 + Ctrl/⌘+K 命令面板。改 static/wb-search.js 记得改这里
WB_SEARCH_VER = "20261202s2"
WB_SEARCH_TAG = '<script src="/static/wb-search.js?v=' + WB_SEARCH_VER + '" defer></script>'
# Agent 待确认弹窗 + 设置页总开关（2026-12-02 二期，wbcore/agent_confirm.py）：每个工作台页面都加载（defer），
# 有等你确认的就弹 3D 窗「Agent 想要 X」[拒绝] [允许这一次]。改 static/agent-confirm.js|css 记得改这里（test_agent_switch 断言）
AC_VER = "20261204ac8"
AC_TAGS = ('<link rel="stylesheet" href="/static/agent-confirm.css?v=' + AC_VER + '">'
           '<script src="/static/agent-confirm.js?v=' + AC_VER + '" defer></script>')
SEARCH_BTN = ('<button type="button" class="pill tb-search" id="wbSearchBtn" title="全局搜索（Ctrl+K / ⌘K）" aria-label="搜索" aria-keyshortcuts="Control+K Meta+K">'
              '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/></svg>'
              '<span class="hide-m">搜索</span><kbd class="hide-m">Ctrl K</kbd></button>')


def _static_gzip(path, data):
    """静态文件压缩结果按 (路径, 长度, crc) 缓存，不用每次重压。"""
    key = (path, len(data), zlib.crc32(data))
    hit = _GZ_CACHE.get(key)
    if hit is None:
        hit = gzip.compress(data, compresslevel=9)
        _GZ_CACHE[key] = hit
    return hit


PWA_FILES = {
    "/manifest.webmanifest": ("application/manifest+json; charset=utf-8", pwa_manifest),
    "/sw.js": ("text/javascript; charset=utf-8", PWA_SW),
    "/favicon.ico": ("image/png", "static/favicon.png"),
    "/apple-touch-icon.png": ("image/png", "static/apple-touch-icon.png"),
    "/static/APlayer.min.js": ("text/javascript; charset=utf-8", "static/APlayer.min.js"),
    "/static/APlayer.min.css": ("text/css; charset=utf-8", "static/APlayer.min.css"),
    "/static/wb-pop.js": ("text/javascript; charset=utf-8", "static/wb-pop.js"),
    "/static/wb-handoff.js": ("text/javascript; charset=utf-8", "static/wb-handoff.js"),
    "/static/wb-common.js": ("text/javascript; charset=utf-8", "static/wb-common.js"),
    "/static/wb-search.js": ("text/javascript; charset=utf-8", "static/wb-search.js"),
    "/static/chat-caretaker-picker.js": ("text/javascript; charset=utf-8", "static/chat-caretaker-picker.js"),
    "/static/wbp-player.js": ("text/javascript; charset=utf-8", "static/wbp-player.js"),
    "/static/wbp-player.css": ("text/css; charset=utf-8", "static/wbp-player.css"),
    "/static/work-records.js": ("text/javascript; charset=utf-8", "static/work-records.js"),
    "/static/work-records.css": ("text/css; charset=utf-8", "static/work-records.css"),
    "/static/calendar-todos.js": ("text/javascript; charset=utf-8", "static/calendar-todos.js"),
    "/static/calendar-todos.css": ("text/css; charset=utf-8", "static/calendar-todos.css"),
    "/static/calendar-hub.js": ("text/javascript; charset=utf-8", "static/calendar-hub.js"),
    "/static/calendar-hub.css": ("text/css; charset=utf-8", "static/calendar-hub.css"),
    "/static/nav-pins.js": ("text/javascript; charset=utf-8", "static/nav-pins.js"),
    "/static/nav-pins.css": ("text/css; charset=utf-8", "static/nav-pins.css"),
    "/static/home-layout.js": ("text/javascript; charset=utf-8", "static/home-layout.js"),   # 首页「编辑首页」（2026-11-30）
    "/static/home-layout.css": ("text/css; charset=utf-8", "static/home-layout.css"),
    "/static/agent-actions.js": ("text/javascript; charset=utf-8", "static/agent-actions.js"),   # 首页「Agent 最近做了什么」（2026-12-02）
    "/static/agent-actions.css": ("text/css; charset=utf-8", "static/agent-actions.css"),
    "/static/agent-confirm.js": ("text/javascript; charset=utf-8", "static/agent-confirm.js"),   # Agent 待确认弹窗 + 总开关（2026-12-02）
    "/static/agent-confirm.css": ("text/css; charset=utf-8", "static/agent-confirm.css"),
    "/static/rules.js": ("text/javascript; charset=utf-8", "static/rules.js"),
    "/static/rules.css": ("text/css; charset=utf-8", "static/rules.css"),
    "/static/backup.js": ("text/javascript; charset=utf-8", "static/backup.js"),   # 设置页「备份与恢复」（2026-11-30）
    "/static/backup.css": ("text/css; charset=utf-8", "static/backup.css"),
    "/static/packs-ext.js": ("text/javascript; charset=utf-8", "static/packs-ext.js"),   # 插件页「安装扩展包」（2026-12-04）
    "/static/packs-ext.css": ("text/css; charset=utf-8", "static/packs-ext.css"),
    "/static/logo.svg": ("image/svg+xml", "static/logo.svg"),
    "/static/favicon.png": ("image/png", "static/favicon.png"),
    "/static/icon-192.png": ("image/png", "static/icon-192.png"),
    "/static/icon-512.png": ("image/png", "static/icon-512.png"),
    "/static/icon-maskable-512.png": ("image/png", "static/icon-maskable-512.png"),
    "/static/apple-touch-icon.png": ("image/png", "static/apple-touch-icon.png"),
}
PAGE_CSS_TAGS = ('<link rel="stylesheet" href="/static/work-records.css?v=20261130wr3">'
                 '<link rel="stylesheet" href="/static/calendar-todos.css?v=20261203tc1">'
                 '<link rel="stylesheet" href="/static/calendar-hub.css?v=20261128ch1">')


def pwa_head(page_css=True):
    """页头的 PWA 标签：主屏幕上的名字跟「系统设置」里的简称，改了立即生效。
    page_css=False：播放器宿主页（顶层外壳，只有 iframe + 播放器）不带工作记录 / 日历的样式，少 3 个阻塞渲染的请求（2026-11-29）。"""
    return ('<link rel="manifest" href="/manifest.webmanifest"><meta name="theme-color" content="#0f766e">'
            '<link rel="icon" type="image/svg+xml" href="/static/logo.svg?v=' + ICON_V + '"><link rel="icon" type="image/png" href="/static/favicon.png?v=' + ICON_V + '">'
            + (PAGE_CSS_TAGS if page_css else '') +
            '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png?v=' + ICON_V + '">'
            '<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">'
            '<meta name="apple-mobile-web-app-title" content="' + esc_attr(app_short()) + '"><meta name="apple-mobile-web-app-status-bar-style" content="default">'
            '<script>if("serviceWorker" in navigator&&window.top===window)addEventListener("load",()=>navigator.serviceWorker.register("/sw.js").catch(()=>{}));if(window.top===window&&navigator.clearAppBadge){const cb=()=>{if(document.visibilityState==="visible")navigator.clearAppBadge().catch(()=>{})};addEventListener("load",cb);document.addEventListener("visibilitychange",cb)}'
            # 点通知：后台脚本发 notify-open，顶层页面自己换页；播放器外壳（window.__wbHost）由外壳在里层换页
            'if("serviceWorker" in navigator&&window.top===window)navigator.serviceWorker.addEventListener("message",e=>{const d=e.data;'
            'if(!d||d.wb!=="notify-open"||typeof d.url!=="string"||window.__wbHost)return;let u;try{u=new URL(d.url,location.href)}catch(x){return}'
            'if(u.origin!==location.origin)return;if(e.ports&&e.ports[0])e.ports[0].postMessage(1);location.assign(u.href)})</script>')


PWA_HEAD = pwa_head()   # 兼容旧名（启动时的值）

ICONS = {
    "plug": '<path d="M9 7V3M15 7V3"/><path d="M6 7h12v4a6 6 0 0 1-12 0z"/><path d="M12 17v4"/>',
    "home": '<path d="M3 10.5 12 3l9 7.5"/><path d="M5 9v12h14V9"/><path d="M10 21v-6h4v6"/>',
    "market": '<path d="M3 17l6-6 4 4 8-8"/><path d="M15 7h6v6"/>',
    "news": '<path d="M4 5h13v14H6a2 2 0 0 1-2-2z"/><path d="M17 9h3v8a2 2 0 0 1-2 2"/><path d="M8 9h5M8 13h5"/>',
    "erp": '<path d="M4 20V11M10 20V4M16 20v-7M2 20h20"/>',
    "agent": '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 14h.01M15 14h.01"/>',
    "ext": '<path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    "star": '<path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/>',
    "link": '<path d="M10 14a4.5 4.5 0 0 0 6.4 0l3-3a4.5 4.5 0 0 0-6.4-6.4l-1 1"/><path d="M14 10a4.5 4.5 0 0 0-6.4 0l-3 3a4.5 4.5 0 0 0 6.4 6.4l1-1"/>',
    "cloud": '<path d="M7 18h10a4 4 0 0 0 .5-8 6 6 0 0 0-11.4 1.6A3.3 3.3 0 0 0 7 18z"/>',
    "timer": '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2.5M9 2h6"/>',
    "note": '<path d="M5 3h10l4 4v14H5z"/><path d="M14 3v5h5M8 12h8M8 16h6"/>',
    "server": '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
    "cal": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
    "warn": '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17.5h.01"/>',
    "box": '<path d="M3 7.5 12 3l9 4.5v9L12 21l-9-4.5z"/><path d="M3 7.5 12 12l9-4.5M12 12v9"/>',
    "theme": '<circle cx="12" cy="12" r="8.5"/><path d="M12 3.5a8.5 8.5 0 0 1 0 17z" fill="currentColor"/>',
    "image": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.8"/><path d="M21 16l-5-5-9 9"/>',
    "key": '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3M14 9l2 2"/>',
    "logout": '<path d="M15 4h4a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1h-4"/><path d="M10 8l-4 4 4 4M6 12h10"/>',
    "chev": '<path d="M15 6l-6 6 6 6"/>',
    "upload": '<path d="M12 15V4M7.5 8.5 12 4l4.5 4.5"/><path d="M4 14v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/>',   # 文件快传（2026-11-27）
    "mail": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3.5 6.5 12 13l8.5-6.5"/>',   # 邮箱（2026-12-01）
    "more": '<rect x="4" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="13.5" y="4" width="6.5" height="6.5" rx="1.5"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.5"/><circle cx="16.75" cy="16.75" r="3.25"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',
}


def icon(k):
    # 不认识的图标名（插件包 nav 没给 icon、用了自己的 key）退回通用插件图标，不让整页 500
    return f'<svg class="i" viewBox="0 0 24 24">{ICONS.get(k) or ICONS["plug"]}</svg>'


# 内核自带的侧栏入口；插件包的入口按 order 插进来（首页 0、Agent 40）
CORE_NAV = [{"key": "home", "url": "/", "title": "首页", "short": "首页", "order": 0, "icon": "home"},
            {"key": "agent", "url": "/?mode=agent", "title": "Agent", "short": "Agent", "order": 40, "icon": "agent"}]


def nav_items():
    """侧栏 / 手机底栏的主入口：内核自带 + 已启用插件包的，按 order 排。"""
    rows = [(n["order"], 0, i, n) for i, n in enumerate(CORE_NAV)]
    for i, (order, it) in enumerate(ext.items_ordered("nav")):
        rows.append((order, 1, i, it))
    return [r[3] for r in sorted(rows, key=lambda r: (r[0], r[1], r[2]))]


CORE_PAGE_TITLE = {"home": "首页", "agent": "Agent", "settings": "系统设置", "records": "工作记录档案", "plugins": "插件"}


def page_title(mode):
    if mode in CORE_PAGE_TITLE:
        return CORE_PAGE_TITLE[mode]
    p = ext.find("page", "mode", mode)
    return p["title"] if p else "首页"



THEME_HEAD = '<script>try{var t=localStorage.getItem("wbp_theme");if(t){document.documentElement.setAttribute("data-theme",t);}}catch(e){}</script>'
# 内嵌页（聊天/指挥中心/原理）跟随工作台的浅/深设置，不跟系统；工作台里切换时 storage 事件同步过来
SUB_THEME = ('<script>(function(){function ap(){var t="light";try{t=localStorage.getItem("wbp_theme")||"light";}catch(e){}'
             'document.documentElement.setAttribute("data-theme",t);}ap();'
             'try{if(window.self!==window.top&&window.parent.location.host===location.host)document.documentElement.classList.add("glass");}catch(e){}'
             # html.wall：工作台外壳真的铺了壁纸（父页 body.has-bg）。只有这时次要文字才加深 / 提亮，关了壁纸外观不变
             'function wl(){var h=document.documentElement,on=false;try{on=h.classList.contains("glass")&&window.self!==window.top&&'
             '!!window.parent.document.body&&window.parent.document.body.classList.contains("has-bg");}catch(e){}'
             'if(on)h.classList.add("wall");else if(window.self!==window.top)h.classList.remove("wall");}wl();'
             'document.addEventListener("DOMContentLoaded",wl);window.addEventListener("load",wl);'
             'window.addEventListener("storage",function(e){if(!e.key||e.key==="wbp_theme")ap();if(!e.key||e.key==="wb_bg_off")setTimeout(wl,0);});'
             '})();</script>'
             '<style>html.glass,html.glass body{background:transparent!important}'
             'html.glass{--card:rgba(255,255,255,.72)!important;--card2:rgba(248,250,252,.62)!important;'
             '--surface:rgba(255,255,255,.72)!important;--surface2:rgba(241,245,244,.62)!important;--hover:rgba(15,118,110,.08)!important}'
             'html.glass[data-theme=dark]{--card:rgba(15,23,42,.48)!important;--card2:rgba(15,23,42,.28)!important;'
             '--surface:rgba(15,23,42,.48)!important;--surface2:rgba(15,23,42,.28)!important;--ag:rgba(30,41,59,.55)!important;--hover:rgba(45,212,191,.08)!important}'
             'html.glass[data-theme=dark] .pool{background:rgba(7,12,24,.4)!important}'
             # 有壁纸时（html.wall）：卡片半透明，次要文字原色对比度不够；聊天 --mute、指挥中心 --muted/--muted2 换深一档 / 亮一档
             'html.wall{--mute:#475569!important;--muted:#475569!important;--muted2:#64748b!important}'
             'html.wall[data-theme=dark]{--mute:#cbd5e1!important;--muted:#cbd5e1!important;--muted2:#94a3b8!important}'
             'html.wall .top p{display:inline-block;padding:2px 10px;border-radius:8px;background:var(--card);'
             'backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px)}'
             'html.glass :is(.side,.main,.head,.bar,.kpi,.panel,.agent,.detail,.lane,.chat-item,.analogy,.diagram,.flows,.pill,.pool,.flow-step,.step,.rule,.box)'
             '{backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px)}</style>')


def with_sub_theme(html, standalone_bg=False):
    head = SUB_THEME + (standalone_bg_html() if standalone_bg else "")
    i = html.find("</head>")
    return html[:i] + head + html[i:] if i >= 0 else head + html


def standalone_bg_html():
    """子页面被单独打开（不在工作台 iframe 里）时，也铺上同一张壁纸并启用毛玻璃，和工作台里看到的一致。
    沿用工作台的设置：wb_bg_off 关闭、wb_bg_wash 遮罩、本次会话 wb_bg_s / 上次 wb_bg_idx 的那张。"""
    imgs = [x.get("url") for x in (get_bing_list() or []) if x.get("url")]
    if not imgs:
        return ""
    return ('<style>.wb-sbg{position:fixed;inset:0;z-index:-2;background:#111 center/cover no-repeat}'
            '.wb-swash{position:fixed;inset:0;z-index:-1;pointer-events:none;background:rgba(244,246,249,var(--wash,.45))}'
            '[data-theme=dark] .wb-swash{background:rgba(11,17,32,var(--wash,.45))}</style>'
            '<script>(function(){try{if(window.self!==window.top)return;}catch(e){return;}'
            'function g(k,d){try{var v=localStorage.getItem(k);return v===null?d:v;}catch(e){return d;}}'
            'if(g("wb_bg_off","0")==="1")return;'
            'var L=' + json.dumps(imgs).replace("</", "<\\/") + ',i=0;'
            'try{var s=parseInt(sessionStorage.getItem("wb_bg_s"),10);if(isNaN(s))s=parseInt(g("wb_bg_idx","0"),10);if(!isNaN(s)&&s>=0&&s<L.length)i=s;}catch(e){}'
            'var u=L[i],w=window.innerWidth||1920,h=window.innerHeight||1080;'
            'if(w<=860&&h>w)u=u.replace("_1920x1080","_768x1280");else if(u.charAt(0)!=="/"&&w*(window.devicePixelRatio||1)<=1500)u=u.replace("_1920x1080","_1366x768");'
            'var wv=parseInt(g("wb_bg_wash","45"),10);if(isNaN(wv))wv=45;'
            'document.documentElement.classList.add("glass");document.documentElement.classList.add("wall");'
            'function put(){var b=document.createElement("div");b.className="wb-sbg";b.style.backgroundImage="url(\\""+u+"\\")";'
            'var m=document.createElement("div");m.className="wb-swash";m.style.setProperty("--wash",wv/100);'
            'document.body.insertBefore(m,document.body.firstChild);document.body.insertBefore(b,document.body.firstChild);}'
            'if(document.body)put();else document.addEventListener("DOMContentLoaded",put);'
            '})();</script>')


def topbar_html(mode, view):
    today = user_date()
    w = peek_weather()
    lunar = lunar_str(today)
    title = page_title(mode)
    if mode == "agent":
        title = "Agent"   # 子页面由页面顶部的分段切换表示
    try:
        fest = countdown_next(today)   # 首页倒计时里隐藏的节日这里也不显示
    except Exception:
        fest = None
    fest_pill = ((f'<span class="pill hide-m">{esc(fest[0])}<b>就是今天</b></span>' if fest[2] == 0 else
                  f'<span class="pill hide-m">距{esc(fest[0])} <b>{fest[2]}</b> 天</span>') if fest else "")
    wx = (f'<span class="pill">{WX_ICON.get(w.get("code", 0), "☀️")} {esc(city_name())} <b>{w["temp"]}°</b></span>' if w
          else f'<span class="pill">{esc(city_name())} 天气未取到</span>')
    macro = "".join(ext.safe_render(it["render"]) for it in ext.items("topbar"))   # 插件包的顶栏小标（如汇率、数据源状态）
    return (f'<header class="topbar wb-glass"><h1><img class="tb-logo" src="/static/logo.svg?v={ICON_V}" alt="">{esc(title)}</h1><div class="strip">{macro}'
            f'<span class="pill clk"><b id="topClock">--:--</b><span class="hide-m">{today.month}月{today.day}日 周{"一二三四五六日"[today.weekday()]}'
            + (f' · {esc(lunar)}' if lunar else "") + '</span></span>'
            f'{wx}{fest_pill}<a class="pill" id="sysPill" href="/#sys"><span class="dot"></span><span class="st-t">检查中</span></a></div>'
            + SEARCH_BTN + '</header>')


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.background import get_bing_list
from wbcore.cncal import countdown_next, lunar_str, next_festivals
from wbcore.util import user_date
from wbcore.plugins import packs as ext
from wbcore.config import BASE
from wbcore.views_pages import AGENT_VIEWS
from wbcore.views_shell import peek_weather
from wbcore.weather import CITY_NAME, WX_ICON, city_name
