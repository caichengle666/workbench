"""页面外壳、侧栏、背景、播放器宿主、登录与改口令页。

从 app.py 拆出的内核模块。
"""
import json, os, re, sys, hashlib, hmac, secrets, time, calendar, urllib.request, urllib.parse, urllib.error, threading, shutil, math
from webui import (SIMPLE_CSS, TOP_JS, NEWS_POP)  # noqa: E402  前端常量


def sidebar_html(mode, cat, level, view=""):
    def a(on, href, inner, cls="nav-a"):
        return f'<a class="{esc_attr(cls + (" on" if on else ""))}" href="{esc_attr(href)}">{inner}</a>'
    parts = ['<a class="brand" href="/"><img class="logo" src="/static/logo.svg?v=' + ICON_V + '" alt=""><span class="lbl">' + esc(app_title()) + '</span></a>']
    # 导航固定（2026-11-28，wbcore/navpins.py）：所有已启用入口都输出；没固定到 PC 的加 pc-off（宽屏隐藏），
    # 已在手机底栏的加 mb-in（窄屏「更多」抽屉里隐藏），所以「更多」= 其余已启用入口 + 底部设置等。
    ents, pcs, bar = nav_entries()
    inbar = set(bar) | {"home"}
    for n in ents:
        k = n["key"]
        cls = "nav-a" + (" pc-off" if k not in pcs else "") + (" mb-in" if k in inbar else "")
        parts.append(f'<a class="{cls}{" on" if nav_on(n, mode, view, pcs) else ""}" href="{esc_attr(n["url"])}" data-nav="{esc_attr(k)}">'
                     f'{icon(n.get("icon") or k)}<span class="lbl">{esc(n["title"])}</span></a>')
    # 导航规矩（2026-11-25）：侧栏只放一级入口，不挂子菜单。子页用页面顶部分段切换（util.seg_tabs），
    # 列表筛选用页面顶部的 chip；包登记的 nav(sub=) 已不再渲染（见 ext.Registrar.nav）。
    if QUICK_LINKS:
        parts.append('<div class="nav-sec">外部链接</div>')
    parts += [f'<a class="nav-a nav-ext" href="{esc_attr(u)}" target="_blank" rel="noopener" title="{esc_attr(s)}"><span class="lbl">{esc(n)}</span><small>↗</small></a>'
              for n, u, s in QUICK_LINKS]
    parts.append('<div class="nav-foot">'
                 '<button class="icon-btn" id="themeBtn" title="浅色 / 深色" data-l="主题">' + icon("theme") + '</button>'
                 '<button class="icon-btn" id="bgSetBtn" title="背景设置" data-l="背景">' + icon("image") + '</button>'
                 '<a class="icon-btn' + (' on' if mode == "settings" else '') + '" href="/?mode=settings" title="系统设置（名称、天气城市、外部链接、状态监控、提醒）" data-l="设置">' + icon("gear") + '</a>'
                 '<a class="icon-btn" href="/change-password" title="修改口令" data-l="口令">' + icon("key") + '</a>'
                 '<a class="icon-btn" href="/logout" title="退出" data-l="退出">' + icon("logout") + '</a>'
                 '<button class="icon-btn" id="collapseBtn" title="收起 / 展开侧栏" style="margin-left:auto">' + icon("chev") + '</button></div>')
    return "".join(parts)


def nav_entries():
    """-> (已启用入口列表, PC 侧栏显示的 key 集合, 手机底栏首页之后的 key 列表)。导航固定出错时退回改动前的行为。"""
    try:
        ents, pc, bar = _np.resolve()
        return [e for e in ents if e["enabled"]], set(pc), bar
    except Exception as ex:
        print("[nav_pins] 读导航固定出错，按原导航显示：%r" % ex, flush=True)
        ents = list(nav_items()) + [dict(c) for c in _np.CORE_EXTRA if not (c["key"] == "records" and _np.records_merged())]
        return ents, set(e["key"] for e in ents), [n["key"] for n in nav_items() if n["key"] != "home"]


def nav_on(n, mode, view, pcs=()):
    k = n["key"]
    if k.startswith("plugin:"):
        return mode == "plugins" and view == k[7:]
    if k == "plugins":
        return mode == "plugins" and not (view and ("plugin:" + view) in pcs)
    return mode == k


def bg_parts():
    imgs = get_bing_list()
    if not imgs:
        return "", ""
    style = ('<style>body.has-bg{background:transparent}'
             '.wb-bg{position:fixed;inset:0;z-index:-2;background:#111}'
             '.wb-bg i{position:absolute;inset:0;background-size:cover;background-position:center;opacity:0;transition:opacity 1.6s ease}'
             '.wb-bg i.on{opacity:1}'
             '.wb-wash{position:fixed;inset:0;z-index:-1;background:rgba(244,246,249,var(--wash,.45));pointer-events:none}'
             '[data-theme=dark] .wb-wash{background:rgba(11,17,32,var(--wash,.45))}'
             '[data-theme=dark] body.has-bg{background:transparent!important}'
             'body.has-bg{--panel:rgba(255,255,255,.72);--panel2:rgba(248,250,252,.5)}'
             '[data-theme=dark] body.has-bg{--panel:rgba(15,23,42,.48);--panel2:rgba(15,23,42,.28);--line:rgba(148,163,184,.18)}'
             'body.has-bg{--muted:#475569;--faint:#64748b;--warn:#b45309;--down:#15803d}'
             '[data-theme=dark] body.has-bg{--muted:#cbd5e1;--faint:#94a3b8;--warn:#fbbf24;--down:#4ade80;--up:#fca5a5}'
             'body.has-bg ::placeholder{color:var(--faint);opacity:1}'
             'body.has-bg .wb-glass'
             '{backdrop-filter:blur(14px) saturate(1.2);-webkit-backdrop-filter:blur(14px) saturate(1.2)}'
             'body.has-bg :is(.nav.wb-glass,.card.wb-glass,.kc.wb-glass,.widget.wb-glass,.bottombar.wb-glass){background:var(--panel)}'
             'body.has-bg .d-head .sub,body.has-bg #news>.meta,body.has-bg .cx-wrap>.meta,body.has-bg .more-h,body.has-bg .embed-note,body.has-bg .content>.pl-help'
             '{background:var(--panel);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-radius:8px;padding:5px 10px}'
             '.embed-frame{background:transparent!important}body.has-bg .d-head .sub{display:inline-block}body.has-bg .embed-note{display:inline-block}'
             '.bg-row{display:flex;gap:6px;margin-top:10px}.bg-row button,.bg-row select{flex:1;font:inherit;font-size:12px;padding:5px 6px;border:1px solid var(--line);border-radius:8px;background:var(--panel2);color:var(--text);cursor:pointer}'
             '.bg-cap{margin-top:10px;font-size:11.5px;line-height:1.5;color:var(--muted)}.bg-cap b{color:var(--text);font-weight:600}'
             '</style>')
    js = ('<div class="wb-bg" id="wbBg"><i class="on"></i><i></i></div><div class="wb-wash" id="wbWash"></div>'
          '<div class="bg-set-panel wb-glass" id="bgSetPanel"><div class="bg-set-t">背景（Bing 壁纸）</div>'
          '<div class="bg-set-v"><span>遮罩</span><span id="bgWhiteVal">45%</span></div>'
          '<input type="range" id="bgWhiteRange" min="0" max="100" step="5" value="45">'
          '<div class="bg-row"><select id="bgEvery" title="轮换间隔"><option value="0">只用今天这张</option><option value="1">每 1 分钟换</option>'
          '<option value="5">每 5 分钟换</option><option value="15">每 15 分钟换</option><option value="60">每小时换</option></select></div>'
          '<div class="bg-row"><button type="button" id="bgPrev">‹ 上一张</button><button type="button" id="bgNext">下一张 ›</button><button type="button" id="bgOff">关闭</button></div>'
          '<div class="bg-cap" id="bgCap"></div></div>'
          '<script>(function(){var L=' + json.dumps(imgs, ensure_ascii=False).replace("</", "<\\/") + ';'
          'var KW="wb_bg_wash",KE="wb_bg_every",KO="wb_bg_off",KI="wb_bg_idx";'
          'function g(k,d){try{var v=localStorage.getItem(k);return v===null?d:v;}catch(e){return d;}}function st(k,v){try{localStorage.setItem(k,String(v));}catch(e){}}'
          'var box=document.getElementById("wbBg"),wash=document.getElementById("wbWash"),ls=box.getElementsByTagName("i"),cur=0,idx=0,timer=null;'
          'var r=document.getElementById("bgWhiteRange"),tv=document.getElementById("bgWhiteVal"),ev=document.getElementById("bgEvery"),cap=document.getElementById("bgCap"),off=document.getElementById("bgOff");'
          'function capt(){var m=L[idx]||{};cap.innerHTML="<b>"+(m.title||"")+"</b><br>"+(m.copyright||"")+"<br>"+(idx+1)+" / "+L.length+(idx===0?" · 今日":"");}'
          'function sz(u){var w=window.innerWidth||1920,h=window.innerHeight||1080;if(w<=860&&h>w)return u.replace("_1920x1080","_768x1280");if(u.charAt(0)!=="/"&&w*(window.devicePixelRatio||1)<=1500)return u.replace("_1920x1080","_1366x768");return u;}'
          'function ss(v){try{if(v===undefined)return sessionStorage.getItem("wb_bg_s");sessionStorage.setItem("wb_bg_s",String(v));}catch(e){return null;}}'
          'var painted=false;function paint(){if(painted)return;painted=true;ls[cur].style.backgroundImage="url(\\""+sz(L[idx].url)+"\\")";}'
          'function show(i,instant){idx=(i+L.length)%L.length;st(KI,idx);ss(idx);painted=true;var u=sz(L[idx].url);var im=new Image();im.onload=function(){var nx=ls[1-cur];nx.style.backgroundImage="url(\\""+u+"\\")";if(instant){nx.style.transition="none";}nx.classList.add("on");ls[cur].classList.remove("on");cur=1-cur;if(instant){setTimeout(function(){nx.style.transition="";},50);}};im.src=u;capt();}'
          'function sched(){if(timer){clearInterval(timer);timer=null;}var m=parseInt(ev.value,10);if(m>0){timer=setInterval(function(){if(!document.hidden){show(idx+1);}},m*60000);}else if(idx!==0){show(0);}}'
          'function setOff(o){if(!o)paint();document.body.classList.toggle("has-bg",!o);box.style.display=wash.style.display=o?"none":"";off.textContent=o?"打开":"关闭";st(KO,o?1:0);}'
          'function wv(v){wash.style.setProperty("--wash",v/100);tv.textContent=v+"%";}'
          'var w=parseInt(g(KW,"45"),10);if(isNaN(w))w=45;r.value=w;wv(w);ev.value=g(KE,"15");'
          'var si=parseInt(g(KI,"0"),10),s0=parseInt(ss(),10);'
          # 每次打开 App 随机一张；同一次打开里切页面沿用这张（浏览器有缓存，不再重复下载）
          'if(ev.value!=="0"&&L.length>1){if(!isNaN(s0)&&s0<L.length){idx=s0;}else{idx=Math.floor(Math.random()*L.length);if(idx===si){idx=(idx+1)%L.length;}}}else{idx=0;}'
          'st(KI,idx);ss(idx);capt();'
          'setOff(g(KO,"0")==="1");sched();'
          'r.addEventListener("input",function(){var v=parseInt(r.value,10);wv(v);st(KW,v);});'
          'ev.addEventListener("change",function(){st(KE,ev.value);sched();});'
          'document.getElementById("bgPrev").onclick=function(){show(idx-1);sched();};document.getElementById("bgNext").onclick=function(){show(idx+1);sched();};'
          'off.onclick=function(){setOff(document.body.classList.contains("has-bg"));};'
          'var b=document.getElementById("bgSetBtn"),p=document.getElementById("bgSetPanel");'
          'if(b){b.addEventListener("click",function(e){e.stopPropagation();p.classList.toggle("open");});}'
          'document.addEventListener("click",function(e){if(!p.contains(e.target)&&e.target!==b){p.classList.remove("open");}});'
          'setInterval(function(){if(document.hidden){return;}fetch("/api/bg").then(function(x){return x.json();}).then(function(d){if(d.ok&&d.images&&d.images.length&&d.images[0].url!==L[0].url){L=d.images;show(0);}}).catch(function(){});},3*3600000);'
          '})();</script>')
    return style, js


def player_widget_html():
    # APlayer 复用博客脚本；音源均为通过登录保护的同源代理。
    return ('<link rel="stylesheet" href="/static/APlayer.min.css?v=1.10.1">'
            '<link rel="stylesheet" href="/static/wbp-player.css?v=20261204ps2">'
            '<div id="wbpAplayer"></div>'
            '<script src="/static/APlayer.min.js?v=1.10.1"></script>'
            '<script src="/static/wbp-player.js?v=20261203p"></script>')


PLAYER_CSS = ("/static/APlayer.min.css?v=1.10.1", "/static/wbp-player.css?v=20261204ps2")
PLAYER_JS = ("/static/APlayer.min.js?v=1.10.1", "/static/wbp-player.js?v=20261203p")


def player_widget_deferred_html():
    """播放器宿主页用（2026-11-29 提速）：播放器样式和脚本等页面 load（含 iframe 里的工作台页）之后、浏览器空闲时再加载，
    手机慢网络下先让工作台页面出来。代码、DOM、唯一的 <audio>、锁屏控制、续播都不变，只是晚一点初始化；
    iframe 一直不 load 时 8 秒兜底。样式先到（最多等 3 秒）再按顺序执行 APlayer → wbp-player（async=false 保序）。"""
    return ('<div id="wbpAplayer"></div><script>(function(){var started=false,css=' + json.dumps(list(PLAYER_CSS))
            + ',js=' + json.dumps(list(PLAYER_JS)) + ';'
            'function scripts(){for(var i=0;i<js.length;i++){var e=document.createElement("script");e.src=js[i];e.async=false;document.body.appendChild(e);}}'
            'function go(){if(started)return;started=true;var left=css.length,fired=false;'
            'function one(){left--;if(left<=0&&!fired){fired=true;scripts();}}'
            'for(var i=0;i<css.length;i++){var l=document.createElement("link");l.rel="stylesheet";l.href=css[i];l.onload=one;l.onerror=one;document.head.appendChild(l);}'
            'setTimeout(function(){if(!fired){fired=true;scripts();}},3000);}'
            'function later(){if(window.requestIdleCallback){requestIdleCallback(go,{timeout:1500});}else{setTimeout(go,1);}}'
            'if(document.readyState==="complete"){later();}else{window.addEventListener("load",later);}'
            'setTimeout(go,8000);})();</script>')


# 插件页导航开关（手机底栏 / PC 侧栏），接口 GET/POST /api/nav/pins（wbcore/navpins.py）。
# 2026-11-28 改版：插件的开关在各自卡片上（PLUGINS_JS 的 .np-slot），顶部只留一行「内核入口」（#navPins）。
NAV_PINS_ASSETS = ('<link rel="stylesheet" href="/static/nav-pins.css?v=20261128d">'
                   '<script defer src="/static/nav-pins.js?v=20261128d"></script>')
NAV_PINS_HTML = (NAV_PINS_ASSETS +
                 '<section class="widget wb-glass np-wrap" id="navPins" aria-label="内核入口导航"><div class="meta">导航设置加载中…</div></section>')




def render_player_host(frame_url):
    # 顶层只承载播放器。工作台页面在同源 iframe 内切换，音频节点不会随导航销毁。
    # 不依赖浏览器在新页面里自动播放；首次播放仍由用户手动点击。
    link = esc_attr(frame_url)
    return (f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
            f'<title>{esc(app_title())}</title>{pwa_head(page_css=False)}{THEME_HEAD}{ui_css_link()}{tz_meta(False)}{WB_COMMON_TAG}<style>'
            '.wb-player-frame{position:fixed;inset:0;width:100%;height:100%;height:100dvh;border:0;display:block;background:#f4f6f9;transition:opacity .14s ease}'
            '.wb-player-frame.wb-player-frame-pending{opacity:0;pointer-events:none}'
            '#wbNavBar{position:fixed;left:0;top:0;height:2px;width:0;z-index:2147483000;background:var(--brand,#0f766e);opacity:0;pointer-events:none;transition:width 8s cubic-bezier(.1,.7,.2,1),opacity .25s}'
            '#wbNavBar.on{opacity:1;width:88%}#wbNavBar.done{opacity:0;width:100%;transition:width .15s,opacity .3s .1s}'
            'body.wb-inner-collapsed .wbp-player{left:86px;width:min(470px,calc(100vw - 104px))}'
            '@media(max-width:860px){body.wb-inner-collapsed .wbp-player{left:12px;right:12px;width:auto;max-width:470px}}'
            '</style></head><body>'
            f'<iframe class="wb-player-frame" id="wbPlayerFrame" src="{link}" title="{esc_attr(app_title())}"></iframe><div id="wbNavBar"></div>'
            f'{player_widget_deferred_html()}'
            r'''<script>(function(){
var frame=document.getElementById("wbPlayerFrame"), observer=null, pending=null, navSeq=0, boundDocs=new WeakSet();
window.__wbHost=1;
/* 切页期间旧 iframe 仍可能持有焦点；让它的 Ctrl+K 也转给当前活动页，而不是已过期的搜索实例。 */
function toggleCurrentSearch(focusFrame){try{var w=frame&&frame.contentWindow;if(w&&w.WBSearch&&w.WBSearch.toggle){w.WBSearch.toggle();if(focusFrame){try{w.focus();}catch(x){}}return true;}}catch(err){}return false;}
window.__wbHostToggleSearch=toggleCurrentSearch;
/* 点通知（2026-12-01）：后台脚本发 notify-open，外壳在里层 iframe 换页，播放器不断；地址不对就不理（后台脚本超时后整页导航） */
if("serviceWorker" in navigator)navigator.serviceWorker.addEventListener("message",function(e){var d=e.data;if(!d||d.wb!=="notify-open"||typeof d.url!=="string")return;
  var u;try{u=new URL(d.url,location.href);}catch(x){return;}if(u.origin!==location.origin)return;
  if(e.ports&&e.ports[0])e.ports[0].postMessage(1);
  if(u.pathname!=="/"){location.assign(u.href);return;}
  u.searchParams.set("_wb_player_frame","1");navigate(u.href);});
function applyTheme(){try{var t=localStorage.getItem("wbp_theme")||"light";document.documentElement.setAttribute("data-theme",t);}catch(e){}}
window.addEventListener("storage",function(e){if(!e.key||e.key==="wbp_theme")applyTheme();});
function refreshCollapsed(target){try{var app=(target||frame).contentDocument.querySelector(".app");document.body.classList.toggle("wb-inner-collapsed",!!(app&&app.classList.contains("collapsed")));}catch(e){}}
function observeFrame(target){if(observer)observer.disconnect();try{var app=target.contentDocument.querySelector(".app");if(app){observer=new MutationObserver(function(){refreshCollapsed(target);});observer.observe(app,{attributes:true,attributeFilter:["class"]});}}catch(e){}refreshCollapsed(target);}
function updateAddress(target){try{var u=new URL(target.contentWindow.location.href);u.searchParams.delete("_wb_player_frame");history.replaceState(null,"",u.pathname+u.search+u.hash);}catch(e){}}
function waitForBackground(target,done){
  var settled=false;function finish(){if(settled)return;settled=true;done();}
  var doc;try{doc=target.contentDocument;}catch(e){finish();return;}
  var layer=doc&&doc.querySelector(".wb-bg i.on"),bg=layer?getComputedStyle(layer).backgroundImage:"";
  var match=bg.match(/url\(["']?(.*?)["']?\)/);if(!match){finish();return;}
  var img=new Image();img.onload=finish;img.onerror=finish;setTimeout(finish,450);img.src=match[1];if(img.complete)finish();
}
var bar=document.getElementById("wbNavBar"),pre=null;
function barStart(){if(!bar)return;bar.className="";void bar.offsetWidth;bar.className="on";}
function barDone(){if(bar)bar.className="done";}
/* 页面 DOM 解析完就切过去，不等图片/外部资源的 load 事件 */
function watchReady(next,seq){
  var t0=Date.now();(function tick(){
    if(pending!==next||seq!==navSeq)return;
    var d=null;try{d=next.contentDocument;}catch(e){}
    if(d&&d.URL!=="about:blank"&&d.readyState!=="loading"&&d.body){activate(next,false,seq);return;}
    if(Date.now()-t0<30000)setTimeout(tick,40);
  })();
}
function navigate(url){
  if(pre&&pre.url===url&&Date.now()-pre.at<20000&&pre.el.parentNode){
    /* 鼠标悬停时已预载：直接用 */
    if(pending&&pending!==pre.el){pending.remove();}
    var el=pre.el;pre=null;var seq=++navSeq;pending=el;barStart();
    el.addEventListener("load",function(){activate(el,false,seq);});watchReady(el,seq);return;
  }
  if(pre){if(pre.el.parentNode&&pre.el!==pending)pre.el.remove();pre=null;}
  if(pending){pending.remove();pending=null;}
  var seq2=++navSeq,next=document.createElement("iframe");next.className="wb-player-frame wb-player-frame-pending";next.title=__WB_TITLE__;
  pending=next;barStart();next.addEventListener("load",function(){activate(next,false,seq2);});
  document.body.appendChild(next);next.src=url;watchReady(next,seq2);
}
function preload(url){
  if(pending)return;
  if(pre&&pre.url===url&&Date.now()-pre.at<20000)return;
  if(pre&&pre.el.parentNode)pre.el.remove();
  var el=document.createElement("iframe");el.className="wb-player-frame wb-player-frame-pending";el.title=__WB_TITLE__;el.setAttribute("aria-hidden","true");el.tabIndex=-1;
  var me={url:url,el:el,at:Date.now()};pre=me;document.body.appendChild(el);el.src=url;
  setTimeout(function(){if(pre===me&&pending!==el){el.remove();pre=null;}},20000);
}
function linkUrl(e,loc){
  var a=e.target.closest&&e.target.closest("a[href]");if(!a||a.hasAttribute("download")||(a.target&&a.target!=="_self"))return "";
  var href=a.getAttribute("href")||"";if(!href||href.charAt(0)==="#")return "";
  var u;try{u=new URL(a.href,loc.href);}catch(err){return "";}
  if(u.origin!==location.origin||u.pathname!=="/")return "";
  if(u.search.indexOf("refresh=")>=0||u.search.indexOf("wx=")>=0)return "";
  u.searchParams.set("_wb_player_frame","1");return u.href;
}
var canHover=window.matchMedia&&matchMedia("(hover:hover) and (pointer:fine)").matches;
function activate(target,initial,seq){
  try{
    if(!initial&&target===frame)initial=true;
    var doc=target.contentDocument,loc=target.contentWindow.location;
    if(loc.origin!==location.origin)return;
    if(doc.querySelector('form[action="/login"]')){if(pending===target){pending=null;target.remove();}location.replace("/");return;}
    var logout=doc.querySelector('a[href="/logout"]');if(logout)logout.target="_top";
    if(!boundDocs.has(doc)){
      boundDocs.add(doc);doc.addEventListener("click",function(e){
        if(e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
        var a=e.target.closest&&e.target.closest("a[href]");if(!a||a.hasAttribute("download")||(a.target&&a.target!=="_self"))return;
        var href=a.getAttribute("href")||"";if(!href||href.charAt(0)==="#")return;
        var u;try{u=new URL(a.href,loc.href);}catch(err){return;}
        if(u.origin!==location.origin||u.pathname!=="/")return;
        u.searchParams.set("_wb_player_frame","1");e.preventDefault();
        try{var on=a.closest(".nav,.bottombar");if(on){Array.prototype.forEach.call(on.querySelectorAll("a.on"),function(x){x.classList.remove("on");});a.classList.add("on");}}catch(err){}
        navigate(u.href);
      },true);
      if(canHover){var ht=0;doc.addEventListener("mouseover",function(e){
        var url=linkUrl(e,loc);clearTimeout(ht);if(!url||url===loc.href)return;
        ht=setTimeout(function(){preload(url);},90);
      });doc.addEventListener("mouseout",function(){clearTimeout(ht);});}
    }
    if(initial){updateAddress(target);observeFrame(target);applyTheme();return;}
    if(seq!==navSeq||pending!==target){target.remove();return;}
    waitForBackground(target,function(){
      if(seq!==navSeq||pending!==target){target.remove();return;}
      var old=frame;if(old)old.removeAttribute("id");target.id="wbPlayerFrame";frame=target;pending=null;target.classList.remove("wb-player-frame-pending");
      updateAddress(target);observeFrame(target);applyTheme();barDone();setTimeout(function(){if(old&&old!==target)old.remove();},180);
    });
  }catch(e){}
}
frame.addEventListener("load",function(){activate(frame,true,0);});
/* 全局搜索（2026-11-30）：焦点在宿主页（播放器）时按 Ctrl/⌘+K，转给当前工作台页面的搜索面板 */
document.addEventListener("keydown",function(e){if(!(e.ctrlKey||e.metaKey)||e.altKey||e.shiftKey||(e.key!=="k"&&e.key!=="K"))return;
  if(toggleCurrentSearch(true)){e.preventDefault();}},true);
})();</script>'''.replace("__WB_TITLE__", json.dumps(app_title(), ensure_ascii=False).replace("</", "<\\/")) + '</body></html>')


# 插件包列表（#news 容器）点开不跳页：弹出卡片（从点的那条位置 3D 放大），内容走 /api/news/item；Ctrl/中键等仍按链接打开
CORE_MODES = ("home", "agent", "settings", "records", "plugins")


def render_shell(mode, cat="", level="", nid="", view="", show_player=True):
    pg = ext.find("page", "mode", mode) if mode not in CORE_MODES else None
    if mode == "agent":
        main = agent_html(view)
    elif mode == "settings":
        main = settings_html()
    elif mode == "records":
        main = work_records_html()
    elif mode == "plugins":
        main = plugins_html(view)
    elif pg:   # 插件包的页面；出错时显示一句话，不拖垮整页
        try:
            main = pg["render"]({"cat": cat, "level": level, "nid": nid, "view": view})
        except Exception as e:
            print("[packs] 页面 %s 出错：%r" % (mode, e), flush=True)
            main = '<div class="empty wb-glass">这个页面出错了，其他功能不受影响。</div>'
    else:
        main = home_html()
    ents, pcs, bar = nav_entries()
    by = dict((n["key"], n) for n in ents)
    tabs = [by[k] for k in ["home"] + [k for k in bar if k != "home"] if k in by]   # 首页 + 前 N 个已固定（navpins.slots()，1–6）
    tab_on = any(nav_on(n, mode, view, pcs) for n in tabs)
    nt = len(tabs) + 1   # 含「更多」；7 个及以上用紧凑样式（UI_CSS 的 .bottombar.bb-dense）
    foot = ('<nav class="bottombar wb-glass' + (" bb-dense" if nt >= 7 else "") + '" data-n="' + str(nt) + '">' + "".join(
        f'<a href="{esc_attr(n["url"])}" data-nav="{esc_attr(n["key"])}" class="{"on" if nav_on(n, mode, view, pcs) else ""}">{icon(n.get("icon") or n["key"])}<span>{esc(n.get("short") or n["title"])}</span></a>'
        for n in tabs)
            + f'<a href="#" id="moreTab" class="{"" if tab_on else "on"}">{icon("more")}<span>更多</span></a></nav>'
            '<div class="nav-mask" id="navMask"></div>'
            '<script>(function(){var m=document.getElementById("moreTab"),k=document.getElementById("navMask"),b=document.body;'
            'function t(o){b.classList.toggle("nav-sheet",o);}m.addEventListener("click",function(e){e.preventDefault();t(!b.classList.contains("nav-sheet"));});'
            'k.addEventListener("click",function(){t(false);});})();</script>')
    bg_style, bg_js = bg_parts()
    frame_nav = "" if show_player else r'''<script>(function(){
      document.addEventListener("click",function(e){
        var a=e.target.closest&&e.target.closest("a[href]");if(!a||e.defaultPrevented||e.button!==0||e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
        var href=a.getAttribute("href")||"";if(!href||href.charAt(0)==="#"||(a.target&&a.target!=="_self"))return;
        try{var u=new URL(a.href,location.href);if(u.origin===location.origin&&u.pathname==="/"){u.searchParams.set("_wb_player_frame","1");a.href=u.pathname+u.search+u.hash;}}catch(err){}
      },true);
    })();</script>'''
    html = (f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>{esc(app_title())}</title>{pwa_head()}{THEME_HEAD}'
            f'{changes_meta()}{tz_meta()}{ui_css_link()}{WB_COMMON_TAG}{WB_POP_TAG}{WB_HANDOFF_TAG}{WB_SEARCH_TAG}{AC_TAGS}{bg_style}</head><body><div class="app{" agent-mode" if mode == "agent" else ""}">'
            f'<aside class="nav wb-glass">{sidebar_html(mode, cat, level, view)}</aside>'
            f'<div class="main">{topbar_html(mode, view)}<main class="content">{main}</main></div></div>'
            f'{foot}{player_widget_html() if show_player else ""}{ext_assets("top", TOP_JS)}{bg_js}{frame_nav}{ext_assets("pop", NEWS_POP)}</body></html>')
    if mode == "home" and not show_player:
        html = home_defer(html)
    return html


def tz_meta(reload=True):
    """设备时区（2026-12-06，wbcore/util.py user_*）：WBC（static/wb-common.js tzSync）拿它和本机时区比，不一样就上报。
    content = 生效偏移分钟|上次上报的 IANA 名|服务器出页时的今天|1（这一页可以重载一次让首屏按新时区重画）或 0。"""
    try:
        st = _util.user_tz_state()
        rep = st.get("reported") or {}
        return '<meta name="wb-tz" content="%s">' % esc_attr("%d|%s|%s|%s" % (st["offset"], rep.get("tz") or "", st["today"], "1" if reload else "0"))
    except Exception:
        return ""


def changes_meta():
    """出页时的变更位置（2026-12-02，wbcore/changes.py）：WBC 打开实时更新连接时从这里补发，出页到连上之间别处改的也不会漏。"""
    try:
        ep, seq = _changes.current()
        return '<meta name="wb-changes" content="%s.%d">' % (ep, seq)
    except Exception:
        return ""


_SYNC_SCRIPT_RE = re.compile(r'<script src="([^"<>]+)"></script>')
IDLE_LOAD_JS = ('<script>(function(){var s=%s;function go(){for(var i=0;i<s.length;i++){var e=document.createElement("script");'
                'e.src=s[i];e.async=false;document.body.appendChild(e);}}function later(){if(window.requestIdleCallback)'
                '{requestIdleCallback(go,{timeout:2000});}else{setTimeout(go,200);}}'
                'if(document.readyState==="complete"){later();}else{window.addEventListener("load",later);}})();</script>')


def home_defer(html):
    """首页 iframe（2026-11-29 提速，手机慢网络）：
    - 所有同步外链脚本改 defer：先把整页 HTML 画出来，脚本下载完按原来的先后顺序在 DOMContentLoaded 前执行；
      页内的内联脚本（__CAL 数据、底栏「更多」、链接改写、壁纸）都不依赖这些外链脚本，所以顺序语义不变。
    - wb-handoff.js 首页用不到（只有插件页里的「交给 Agent」），改成 load 之后空闲时再加载。"""
    if WB_HANDOFF_TAG in html:
        src = re.search(r'src="([^"]+)"', WB_HANDOFF_TAG).group(1)
        html = html.replace(WB_HANDOFF_TAG, "", 1)
        html = html.replace("</body></html>", (IDLE_LOAD_JS % json.dumps([src])) + "</body></html>", 1)
    return _SYNC_SCRIPT_RE.sub(r'<script defer src="\1"></script>', html)


def page_simple(title, inner):
    inner = inner.replace('<div class="login">', '<div class="login"><div class="brandrow"><img class="logo" src="/static/logo.svg?v=' + ICON_V + '" alt=""><b>' + esc(app_title()) + '</b></div>', 1)
    return (f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(title)} · {esc(app_title())}</title>{pwa_head()}'
            f'{THEME_HEAD}<style>{SIMPLE_CSS}</style></head><body>{inner}</body></html>')


def login_html(err="", next_url="/"):
    e = f'<div class="err">{esc(err)}</div>' if err else ""
    return page_simple("登录", f'<div class="login"><h2>登录</h2><p>请输入访问口令</p>{e}'
                       f'<form method="post" action="/login"><input type="hidden" name="next" value="{esc_attr(next_url)}">'
                       '<input type="password" name="password" placeholder="口令" autofocus autocomplete="current-password">'
                       '<button type="submit">进入</button></form></div>')


def change_password_html(forced=False, err=""):
    note = "当前还是默认口令，先改一个再用。" if forced else "改完后所有设备都要重新登录。"
    e = f'<div class="err">{esc(err)}</div>' if err else ""
    return page_simple("修改口令", f'<div class="login"><h2>修改口令</h2><p>{note}</p>{e}'
                       '<form method="post" action="/change-password">'
                       '<input type="password" name="old" placeholder="当前口令" autocomplete="current-password">'
                       '<input type="password" name="new" placeholder="新口令（至少 8 位）" autocomplete="new-password">'
                       '<input type="password" name="new2" placeholder="再输一次新口令" autocomplete="new-password">'
                       '<button type="submit">修改</button></form>'
                       + ('' if forced else '<p style="margin-top:14px"><a href="/">← 回工作台</a></p>') + '</div>')


def peek_weather():
    if WX_CACHE["at"] == 0:
        _wx_load_disk()
    return WX_CACHE["data"]


# ---- 跨模块引用（放在文件末尾，避免循环导入；函数运行时才用到）----
from wbcore.plugins import packs as ext
from wbcore.background import get_bing_list
from wbcore.config import APP_TITLE, QUICK_LINKS, app_title
from wbcore.util import esc, esc_attr, ICON_V
from wbcore import util as _util
from wbcore.views_assets import (PWA_HEAD, pwa_head, THEME_HEAD, WB_COMMON_TAG, WB_POP_TAG, WB_HANDOFF_TAG, WB_SEARCH_TAG, AC_TAGS, ext_assets, icon, nav_items,
    topbar_html, ui_css_link)
from wbcore.views_home import home_html, work_records_html
from wbcore.views_pages import agent_html, plugins_html, settings_html
from wbcore import navpins as _np  # noqa: E402
from wbcore import changes as _changes  # noqa: E402
from wbcore.weather import WX_CACHE, _wx_load_disk
