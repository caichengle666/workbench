"""Agent/接入/设置等页面。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from datetime import date, datetime, timedelta, timezone
from webui import (CONNECT_JS, SETTINGS_JS, SYSTEM_JS, NAVIDROME_SETTINGS_JS, PLUGINS_JS)  # noqa: E402  前端常量

from wbcore.chat import CHAT_AGENTS


AGENT_VIEWS = {"command": ("🎛️ 指挥中心", "/command-center/", "值班状态 · 任务队列 · 我们的连法"),
               "chat": ("💬 Agent 聊天", "/chat", "和 " + " / ".join(a[1] for a in CHAT_AGENTS) + " 对话"),
               "principle": ("📖 工作台原理", "/command-center/#how", "已合并进指挥中心"),
               "connect": ("🔌 接入与调试", "", "令牌、连接命令、在线状态、收发自测")}

def connect_html():
    return ('<div class="cx-wrap"><div class="d-head"><h2>接入与调试</h2><span class="sub">muse 用自己的令牌长连进来，消息秒到；这里看状态、拿命令、做自测</span></div>'
            '<div class="meta" style="margin-bottom:12px">客户端脚本在仓库 <code>dispatch/agent_listen.py</code>（纯标准库）。muse 走 Tailscale 时把 WB_URL 换成盒子的内网地址。'
            '令牌只在登录后可见，泄露了就点「重新生成」。</div>'
            '<div class="widget wb-glass cx-card" id="cx-pub"></div>'
            '<div id="cx-list"><div class="meta">加载中…</div></div></div>'
            + ext_assets("connect", "<script>" + CONNECT_JS + "</script>"))


PUSH_JS = r"""
(function(){
var $=function(id){return document.getElementById(id)};
var esc=WBC.esc;   // 公共库 static/wb-common.js
function post(u,b){return WBC.post(u,b,{soft:1})}
function get(u){return WBC.api("GET",u,null,{soft:1,cache:"no-store"})}
// 订阅要在最外层窗口做（Service Worker 注册在那里；工作台页面在播放器宿主的同源 iframe 里）
var W=window;try{if(window.top&&window.top.navigator)W=window.top}catch(e){W=window}
var nav=W.navigator,ua=nav.userAgent||"";
var isIOS=/iPhone|iPad|iPod/.test(ua)||(/Macintosh/.test(ua)&&nav.maxTouchPoints>1);
var standalone=(W.matchMedia&&W.matchMedia("(display-mode: standalone)").matches)||nav.standalone===true;
var supported=("serviceWorker" in nav)&&("PushManager" in W)&&("Notification" in W);
var S=null,mine="",busy=false,CN={on:true,time:"09:00"};
function res(ok,msg){var r=$("pu-res");if(!r)return;r.className="ak-res "+(ok?"ok":"bad");r.textContent=(ok?"✓ ":"✗ ")+msg}
function devName(){if(isIOS)return /iPad/.test(ua)||nav.maxTouchPoints>1&&/Macintosh/.test(ua)?"iPad":"iPhone";if(/Android/.test(ua))return "安卓手机";if(/Windows/.test(ua))return "Windows 电脑";if(/Macintosh/.test(ua))return "Mac";return "这台设备"}
function b64(s){s=s.replace(/-/g,"+").replace(/_/g,"/");while(s.length%4)s+="=";var r=atob(s),a=new Uint8Array(r.length);for(var i=0;i<r.length;i++)a[i]=r.charCodeAt(i);return a}
function reg(){return nav.serviceWorker.register("/sw.js").then(function(){return nav.serviceWorker.ready})}
function current(){if(!supported)return Promise.resolve(null);return reg().then(function(r){return r.pushManager.getSubscription()}).catch(function(){return null})}
function ago(t){if(!t)return "";var d=Math.floor(Date.now()/1000)-t;if(d<90)return "刚刚";if(d<3600)return Math.floor(d/60)+" 分钟前";if(d<86400)return Math.floor(d/3600)+" 小时前";return Math.floor(d/86400)+" 天前"}
function hint(){
 if(isIOS&&!standalone)return '<div class="ak-meta pu-tip">iPhone / iPad 要先装到主屏幕：用 Safari 打开工作台 → 底部「分享」→「添加到主屏幕」，再从主屏幕图标打开，回到这里点「在这台设备开启」。需要 iOS 16.4 以上。</div>';
 if(!supported)return '<div class="ak-meta pu-tip">这个浏览器不支持推送通知。安卓请用 Chrome / Edge，电脑用 Chrome、Edge、Firefox 或 Safari。</div>';
 if(W.Notification.permission==="denied")return '<div class="ak-meta pu-tip">这台设备已拒绝通知。要在系统设置（或浏览器的网站设置）里把工作台的通知改回「允许」，再回来开启。</div>';
 return "";}
function render(){var c=$("pu-card");if(!c||!S)return;
 var on=!!mine,subs=S.subs||[],p=S.prefs||{};
 var st=on?'<span class="ak-ok">● 这台设备已开启</span>':'<span class="ak-no">这台设备未开启</span>';
 var btn=on?'<button data-pu="off">在这台设备关闭</button>':'<button class="btn" data-pu="on"'+(supported&&!(isIOS&&!standalone)&&W.Notification.permission!=="denied"?'':' disabled')+'>在这台设备开启</button>';
 var list=subs.map(function(x){var me=x.id===mine;return '<div class="pu-dev"><span class="pu-dn"><b>'+esc(x.label)+'</b>'+(me?' <small class="ak-ok">本机</small>':'')+'<small>'+esc(x.host)+(x.last_ok?' · 上次送达 '+ago(x.last_ok):'')+'</small>'+(x.last_err?'<small class="ak-no">'+esc(x.last_err)+'</small>':'')+'</span>'+
  '<button data-pu="test" data-id="'+esc(x.id)+'">测试</button><button class="sy-ic sy-del" data-pu="del" data-id="'+esc(x.id)+'" title="移除这台设备">×</button></div>'}).join("")||'<div class="meta">还没有设备开启</div>';
 c.querySelector(".widget-b").innerHTML='<div class="ak-row">'+btn+(subs.length?'<button data-pu="test">给全部设备发测试</button>':'')+'</div>'+hint()+
  '<div class="pu-prefs"><label><input type="checkbox" data-pp="notify"'+(p.notify!==false?' checked':'')+'> 工作台提醒（每早简报、待办、插件提醒…）</label>'+
  '<label><input type="checkbox" data-pp="agent"'+(p.agent!==false?' checked':'')+'> Agent 发来的消息</label>'+
  '<label><input type="checkbox" data-pp="mail"'+(p.mail!==false?' checked':'')+'> 邮件（验证码 / 新邮件，各邮箱账号在「邮箱 → 账号 → 编辑」里选推哪些）</label>'+
  '<label><input type="checkbox" data-cn="on"'+(CN.on!==false?' checked':'')+'> 日程提醒通知（工作记录的提醒日期等），每天 <input type="time" data-cn="time" value="'+esc(CN.time||"09:00")+'" style="width:auto"> 推一次</label></div>'+
  '<div class="pu-devs">'+list+'</div><div class="ak-res" id="pu-res"></div>'+
  '<div class="ak-meta">点通知直接打开对应的聊天；同一个会话只留最新一条，不会刷满屏。开关对全部设备生效。</div>';
 c.querySelector(".widget-h").innerHTML='<h2>手机通知</h2>'+st;}
function load(){get("/api/calendar/notify").then(function(r){if(r&&r.ok){CN=r.conf;render()}});return Promise.all([get("/api/push/status"),current()]).then(function(a){S=a[0]&&a[0].ok?a[0]:{subs:[],prefs:{}};var sub=a[1];mine="";
 if(sub){return post("/api/push/subscribe",{subscription:sub.toJSON(),label:devName()}).then(function(r){if(r&&r.ok&&r.sub){mine=r.sub.id;return get("/api/push/status").then(function(s){if(s&&s.ok)S=s})}})}
 }).then(render,function(){S=S||{subs:[],prefs:{}};render()})}
function enable(){if(busy)return;busy=true;res(true,"正在开启…");
 var ask=W.Notification.permission==="granted"?Promise.resolve("granted"):new Promise(function(ok){var r=W.Notification.requestPermission(ok);if(r&&r.then)r.then(ok)});
 ask.then(function(pm){if(pm!=="granted")throw new Error(pm==="denied"?"你拒绝了通知权限":"没有允许通知");return reg()})
 .then(function(r){return r.pushManager.getSubscription().then(function(s){return s||r.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:b64(S.publicKey)})})})
 .then(function(sub){return post("/api/push/subscribe",{subscription:sub.toJSON(),label:devName()})})
 .then(function(r){if(!r||!r.ok)throw new Error((r&&r.msg)||"保存失败");mine=r.sub.id;return post("/api/push/test",{id:mine})})
 .then(function(t){busy=false;return load().then(function(){res(!!(t&&t.ok),t&&t.ok?"已开启，测试通知已发出":"已开启，但测试没送达："+((t&&t.results&&t.results[0]&&t.results[0].msg)||(t&&t.msg)||""))})})
 .catch(function(e){busy=false;render();var m=(e&&e.message)||"开启失败";if(/permission denied/i.test(m))m="浏览器不让这个页面订阅推送（无痕窗口常见；iPhone 要从主屏幕图标打开）";else if(/push service|AbortError|registration/i.test(m))m="浏览器的推送服务连不上（"+m+"）。安卓要能连上 Google 推送服务；电脑浏览器同理";res(false,m)})}
function disable(){if(busy)return;busy=true;current().then(function(s){var ep=s?s.endpoint:"";return (s?s.unsubscribe().catch(function(){}):Promise.resolve()).then(function(){return post("/api/push/unsubscribe",{id:mine,endpoint:ep})})})
 .then(function(){busy=false;mine="";return load()}).then(function(){res(true,"这台设备已关闭通知")},function(){busy=false;res(false,"关闭失败")})}
document.addEventListener("click",function(e){var b=e.target.closest&&e.target.closest("[data-pu]");if(!b||!$("pu-card")||!$("pu-card").contains(b))return;e.preventDefault();var a=b.getAttribute("data-pu"),id=b.getAttribute("data-id")||"";
 if(a==="on")enable();else if(a==="off")disable();
 else if(a==="test"){b.disabled=true;res(true,"发送中…");post("/api/push/test",id?{id:id}:{}).then(function(r){b.disabled=false;var rs=(r&&r.results)||[];var bad=rs.filter(function(x){return !x.ok});
  res(!!(r&&r.ok)&&!bad.length,r&&r.ok?(bad.length?"部分没送达："+bad.map(function(x){return x.label+" "+x.msg}).join("；"):"已发出，留意手机"):((r&&r.msg)||(bad[0]&&bad[0].msg)||"没送达"));load()})}
 else if(a==="del"){if(!confirm("移除这台设备的通知？"))return;post("/api/push/unsubscribe",{id:id}).then(function(){if(id===mine){current().then(function(s){if(s)s.unsubscribe().catch(function(){})});mine=""}load()})}});
document.addEventListener("change",function(e){var c=e.target.getAttribute&&e.target.getAttribute("data-cn");if(c){var cb={};cb[c]=c==="on"?!!e.target.checked:e.target.value;post("/api/calendar/notify",cb).then(function(r){res(!!(r&&r.ok),r&&r.ok?"已保存":((r&&r.msg)||"保存失败"));if(r&&r.ok)CN=r.conf});return}});
document.addEventListener("change",function(e){var k=e.target.getAttribute&&e.target.getAttribute("data-pp");if(!k)return;var b={};b[k]=!!e.target.checked;post("/api/push/prefs",b).then(function(r){res(!!(r&&r.ok),r&&r.ok?"已保存":"保存失败");if(r&&r.ok&&S)S.prefs=r.prefs})});
load();
})();
"""


def settings_html():
    """系统设置：工作台自己的配置。插件的启用、参数、密钥、删除都在「插件」页（这里只留一条入口）。"""
    return ('<div class="d-head"><h2>系统设置</h2><span class="sub">工作台自己的配置 · 改了立即生效 · 密钥只存在本机（权限 600），不进 Git</span></div>'
            '<div id="sy-list"><div class="meta">加载中…</div></div>'
            + AC_SET_HTML +
            '<div class="widget wb-glass ak-card" id="pu-card"><div class="widget-h"><h2>手机通知</h2></div><div class="widget-b"><div class="meta">加载中…</div></div></div>'
            '<div class="widget wb-glass ak-card" id="nd-card"><div class="widget-b"><div class="meta">加载中…</div></div></div>'
            + BACKUP_HTML
            + ext_assets("settings", "<script>" + SYSTEM_JS + "</script><script>" + NAVIDROME_SETTINGS_JS + "</script><script>" + PUSH_JS + "</script>"))


# 「让 Agent 直接动手（能撤销的）」总开关（2026-12-02 二期，wbcore/agent_confirm.py）：内容由 static/agent-confirm.js 画（脚本每页都加载）
AC_SET_HTML = ('<div class="widget wb-glass ak-card ac-set" id="acSet"><div class="widget-h"><h2>Agent 动手</h2></div>'
               '<div class="widget-b"><div class="meta">加载中…</div></div></div>')


# 备份与恢复（2026-11-30，wbcore/backup.py + static/backup.js|css）：设置页里一张卡片，弹窗用 WBPop
BACKUP_VER = "20261204bk5"
BACKUP_HTML = ('<link rel="stylesheet" href="/static/backup.css?v=' + BACKUP_VER + '">'
               '<div class="widget wb-glass ak-card bk-card" id="bk-card"><div class="widget-h"><h2>备份与恢复</h2></div>'
               '<div class="widget-b"><div class="meta">加载中…</div></div></div>'
               '<script defer src="/static/backup.js?v=' + BACKUP_VER + '"></script>')


RULES_VIEW = "_rules"   # 插件页分段「联动」（以 _ 开头，不会和插件 id 撞名）
# 联动页（2026-11-28 第二期，wbcore/plugins/rules.py + static/rules.js）：规则列表、模板、编辑弹窗、试运行、执行记录
RULES_HTML = ('<link rel="stylesheet" href="/static/rules.css?v=20261203tc1">'
              '<script defer src="/static/rules.js?v=20261203r4"></script>'
              '<div id="rulesApp" class="rl-app"><div class="meta">加载中…</div></div>')


# 「能力与授权」分段（view=_caps）2026-12-02 二期去掉：导航里不再有，旧地址由 handler.py 302 到系统设置的总开关（#acSet）；
# static/capabilities.js|css 已删除，旧资源 URL 返回 404；旧页面地址仍保留 302 兼容。


def rules_html():
    return (plugin_tabs(RULES_VIEW) + '<div class="d-head"><h2>联动</h2><span class="sub">当[事件]且[条件] → 做[动作]；'
            '保存规则 = 授权它的动作；Agent 提议的规则要你点「启用」才生效</span></div>' + RULES_HTML)


# 安装扩展包（2026-12-04，wbcore/plugins/packs_ext.py + static/packs-ext.js|css）：插件页顶部按钮 → 3D 弹窗，不跳页
PACKS_EXT_VER = "20261204px1"
PACKS_EXT_TAGS = ('<link rel="stylesheet" href="/static/packs-ext.css?v=' + PACKS_EXT_VER + '">'
                  '<script defer src="/static/packs-ext.js?v=' + PACKS_EXT_VER + '"></script>')


def plugins_html(view=""):
    if view == RULES_VIEW:
        return rules_html()
    pid = view if isinstance(view, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,31}", view or "") else ""
    name = _ph.plugin_name(pid) if pid else ""
    if name:   # 单个插件自己的页面：「插件」页顶部分段点插件名进来，内容由 manifest 里的操作和设置自动生成
        return (plugin_tabs(pid) + '<div class="d-head"><h2>' + esc(name) + '</h2></div>'
                + (('<div class="widget wb-glass pl-pagew"><iframe class="pl-frame" id="plFrame" src="/plugin-ui/' + esc_attr(pid) + '/index.html" '
                    'title="' + esc_attr(name) + '" loading="lazy"></iframe></div>') if _ph.plugin_status(pid) == "on" and _ph.plugin_has_page(pid) else "")
                + NAV_PINS_ASSETS + PACKS_EXT_TAGS + '<div id="pl-list" data-only="' + esc_attr(pid) + '"><div class="meta">加载中…</div></div>'
                + ext_assets("plugins", "<script>" + PLUGINS_JS + "</script>"))
    return (plugin_tabs("") + '<div class="d-head"><h2>插件</h2><span class="sub">上传只会创建待检查草稿；预览/试跑后还要由你显式启用</span></div>'
            '<div class="pl-bar"><input id="pl-upload-file" type="file" accept=".zip,application/zip" aria-label="选择 ZIP 插件包">'
            '<button class="btn" data-pl="upload">上传 ZIP 并校验</button><span class="meta" id="pl-upload-status" role="status"></span>'
            '<button type="button" id="pxOpen" data-px-open="1" title="上传扩展包 zip（完整权限的整包功能，比如自己写的专用页面）">安装扩展包</button>'
            '<button data-pl="reload">刷新列表</button></div>' + PACKS_EXT_TAGS +
            '<div class="pl-help" style="margin:0 0 14px">ZIP 根目录需直接包含 manifest.json，可带 plugin.py 和 page/ 页面资源；最多 8MB、50 个文件。上传会静态校验并放入草稿，不会安装或启用。Python 试跑在工作台服务端执行，并非操作系统安全沙箱；只上传你信任的代码。写法见 docs/PLUGIN_DEV.md。</div>'
            + NAV_PINS_HTML +
            '<div id="pl-list"><div class="meta">加载中…</div></div>'
            + ext_assets("plugins", "<script>" + PLUGINS_JS + "</script>"))


def agent_tabs(view):
    off = 0
    try:
        off = sum(1 for a in chat_agent_status() if a.get("status") == "offline")
    except Exception:
        pass
    cur = view if view in ("command", "connect") else "chat"
    return seg_tabs([("chat", "/?mode=agent", "聊天", ""),
                     ("command", "/?mode=agent&view=command", "指挥中心", ""),
                     ("connect", "/?mode=agent&view=connect", "接入", ("%d 个 Agent 离线" % off) if off else "")],
                    cur, "Agent 页面")


def plugin_tabs(pid):
    try:
        navp = _ph.nav_plugins()
    except Exception:
        navp = []
    return seg_tabs([("", "/?mode=plugins", "全部插件", ""), (RULES_VIEW, "/?mode=plugins&view=" + RULES_VIEW, "联动", "")]
                    + [(p["id"], "/?mode=plugins&view=" + p["id"], p["title"], "") for p in navp], pid, "插件页面")


AGENT_FRAME_JS = (
    # 手机上进入某个会话时收起顶部分段，给聊天让出空间；聊天页（同源 iframe）用 postMessage 告诉外壳
    '<script>(function(){addEventListener("message",function(e){if(e.origin!==location.origin||!e.data||e.data.wb!=="chat-open")return;'
    'document.body.classList.toggle("agent-in-conv",!!e.data.open);});})();</script>')


def agent_html(view):
    if view == "connect":
        return agent_tabs(view) + connect_html()
    t, src, sub = AGENT_VIEWS.get(view, AGENT_VIEWS["chat"])
    return agent_tabs(view) + AGENT_FRAME_JS + (f'<iframe class="embed-frame" src="{esc_attr(src)}" title="{esc_attr(t)}"></iframe>'
            f'<div class="embed-note">打不开时，<a href="{esc_attr(src)}" target="_blank" rel="noopener">在新窗口打开 →</a></div>')


def card_agents():
    try:
        ags = chat_agent_status()
    except Exception:
        ags = []
    dotc = {"offline": "bad", "live": "ok"}
    def _row(a):
        off = a["status"] == "offline"
        av_cls = "ag-av off" if off else "ag-av"
        av_title = ' title="已掉线"' if off else ""
        off_hidden = "" if off else " hidden"
        img = ('<img src="' + esc_attr(a["img"]) + '" alt="" loading="lazy" onerror="this.remove()">') if a.get("img") else ""
        return (f'<a class="ag-row" data-id="{esc_attr(a["id"])}" href="/?mode=agent" style="color:inherit;text-decoration:none">'
                f'<span class="{av_cls}"{av_title}><span class="ag-in">{esc(a.get("initial") or a["name"][:1])}</span>{img}'
                f'<span class="dot {dotc.get(a["status"], "warn")}"></span></span>'
                f'<span class="ag-tx"><b>{esc(a["name"])}</b><span class="ag-off"{off_hidden}>离线</span> <small style="color:var(--faint)">{esc(a["role"])}</small>'
                f'<div class="s">{esc((a.get("lastText") or "还没有消息")[:40])}</div></span>'
                f'<span class="ag-st">{esc(a["statusText"].split("·")[0].strip())}</span></a>')
    rows = "".join(_row(a) for a in ags) or '<div class="meta">还没有 Agent</div>'
    opts = "".join(f'<option value="{esc_attr(a["id"])}">{esc(a["name"])}</option>' for a in ags)
    send = ('<div class="ag-send"><select id="agSel">' + opts + '</select>'
            '<input id="agInput" placeholder="给 Agent 派个活…" maxlength="2000"><button class="btn" id="agBtn">发送</button></div>'
            '<div class="ag-msg" id="agMsg"></div>'
            + (f'<div class="src-row">每早 {brief_hour()} 点自动发简报到 {esc(notify_agent())} 的聊天 · <a href="#" id="briefNow">现在发一份</a></div>'
               if ext.items("brief") else "")) if ags else ""
    return ('<div class="widget wb-glass s4">'
            '<div class="widget-h"><h2>' + icon("agent") + 'Agent</h2>'
            '<a class="more" href="/?mode=agent&view=command">指挥中心 →</a></div>'
            f'<div class="widget-b">{rows}{send}</div></div>')


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.plugins import packs as ext
from wbcore.agent import chat_agent_status
from wbcore.config import brief_hour, notify_agent
from wbcore.util import esc, esc_attr, seg_tabs  # seg_tabs 2026-11-25 移到 util，包也能用；这里保留同名引用
from wbcore.views_assets import ext_assets, icon
from wbcore.plugins import host as _ph
from wbcore.views_shell import NAV_PINS_ASSETS, NAV_PINS_HTML  # noqa: E402  插件页「导航显示」（2026-11-28）
