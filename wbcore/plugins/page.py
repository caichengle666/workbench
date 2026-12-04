"""页面插件（设计决定 §13.1：启用后按可信同源 iframe 加载；草稿放沙箱 iframe 预览）。

插件目录里放 page/index.html（可带 .js/.css/图片），就是页面插件：
- 启用后：「插件」页顶部分段点插件名，页面顶部用 iframe 加载 /plugin-ui/<id>/index.html（同源、要登录），
  页面里 <script src="/plugin-sdk.js"></script> 后用 WB.call("能力名", {参数}) 按能力名调用（短名 = 自己的能力），
  WB.emit("事件名", {payload}) 发自己声明的事件（都返回 Promise）。
- 页面身份：服务端返回 index.html 等页面时注入 <meta name="wb-plugin-token">，令牌 = HMAC(插件 id + 当前会话)，
  SDK 带在 X-WB-Plugin 头里；POST /api/plugin-page/call|emit 只按令牌认调用方 plugin:<id>，请求体里自报的插件 id 一律不认。
  权限和插件后端一样：read 直接调，write 只能调自己的（调别人的 403 cross_write，改发事件 WB.emit），high 不能从页面发起。
  注意：启用后的页面是可信同源代码，能读到同源的其他页面，这个令牌防的是误用和伪造请求体，不是隔离边界（见 PLUGIN_DEV.md §0.3）。
- 草稿：插件页 / 聊天卡片「预览页面」在沙箱 iframe 里打开 /plugin-draft-ui/<令牌>/<id>/index.html，
  响应头 CSP sandbox（不同源、拿不到登录态、connect-src 'none'），WB.call 经 postMessage 交给工作台页面转到
  /api/plugin-admin/draft-exec（preview=true：只许本插件的 read 能力；草稿数据、消息不真发）；WB.emit 在预览里直接拒绝。
  预览令牌按任务和小时签名，进程重启后失效。
"""
import hashlib
import hmac
import os
import re
import secrets
import time

from wbcore.plugins import host as _ph

PAGE_DIR = "page"
FILE_MAX = 2 * 1024 * 1024
TYPES = {"html": "text/html; charset=utf-8", "js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
         "json": "application/json; charset=utf-8", "svg": "image/svg+xml", "png": "image/png", "jpg": "image/jpeg",
         "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp", "ico": "image/x-icon", "woff2": "font/woff2",
         "txt": "text/plain; charset=utf-8"}
SEG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}")
DRAFT_CSP = "sandbox allow-scripts allow-forms allow-modals; default-src 'self' 'unsafe-inline' data:; connect-src 'none'"
_SECRET = secrets.token_bytes(32)


def page_root(base_dir, pid):
    return os.path.join(base_dir, pid, PAGE_DIR)


def has_page(base_dir, pid):
    return os.path.isfile(os.path.join(page_root(base_dir, pid), "index.html"))


def resolve(base_dir, pid, rel):
    """返回 (绝对路径, content-type) 或 None。只认 page/ 下、白名单扩展名、最多 4 层的文件。"""
    if not _ph.ID_RE.fullmatch(pid or ""):
        return None
    parts = [p for p in (rel or "index.html").split("/") if p]
    if not parts or len(parts) > 4 or any(not SEG_RE.fullmatch(p) or p in (".", "..") for p in parts):
        return None
    ext = parts[-1].rsplit(".", 1)[-1].lower() if "." in parts[-1] else ""
    if ext not in TYPES:
        return None
    root = os.path.realpath(page_root(base_dir, pid))
    fp = os.path.realpath(os.path.join(root, *parts))
    if not fp.startswith(root + os.sep) or not os.path.isfile(fp) or os.path.getsize(fp) > FILE_MAX:
        return None
    return fp, TYPES[ext]


def _sig(tid, hour):
    return hmac.new(_SECRET, ("draft-ui:%s:%d" % (tid, hour)).encode(), hashlib.sha256).hexdigest()[:24]


def draft_token(tid):
    return "%s.%s" % (tid, _sig(tid, int(time.time() // 3600)))


def page_token(pid, sess):
    """启用后页面插件的身份令牌：<pid>.<HMAC(pid, 会话)>。换会话、进程重启都失效（刷新页面就有新的）。"""
    h = hashlib.sha256(str(sess or "").encode()).hexdigest()
    return "%s.%s" % (pid, hmac.new(_SECRET, ("page:%s:%s" % (pid, h)).encode(), hashlib.sha256).hexdigest()[:32])


def page_token_pid(tok, sess):
    """令牌有效（是这个会话签给这个插件的）返回插件 id，否则 None。"""
    try:
        pid, _sig_ = str(tok or "").split(".", 1)
    except ValueError:
        return None
    if not _ph.ID_RE.fullmatch(pid) or not sess:
        return None
    return pid if hmac.compare_digest(page_token(pid, sess), str(tok)) else None


def inject_token(body, tok):
    """把 <meta name="wb-plugin-token"> 放进页面 <head> 开头（没有 <head> 就放最前面）。"""
    meta = ('<meta name="wb-plugin-token" content="%s">' % tok).encode()
    m = re.search(rb"<head[^>]*>", body[:4096], re.I)
    if m:
        return body[:m.end()] + meta + body[m.end():]
    return meta + body


def page_call(pid, emit, payload):
    """POST /api/plugin-page/call {capability, args} | /emit {event, payload, dedupe_key}，调用方 = plugin:<pid>。"""
    from wbcore.plugins import capabilities as _caps
    from wbcore.plugins import events as _events
    body = payload if isinstance(payload, dict) else {}
    if emit:
        name = str(body.get("event") or "")
        if name and "." not in name:
            name = "%s.%s" % (pid, name)
        eid = _events.emit("plugin:" + pid, name[:80], body.get("payload") if isinstance(body.get("payload"), dict) else {},
                           dedupe_key=None if body.get("dedupe_key") is None else str(body.get("dedupe_key"))[:200])
        if not eid:
            return 400, {"ok": False, "error": "rejected", "msg": "事件「%s」被拒：没在 manifest emits 里声明或 payload 不合格" % name[:64]}
        return 200, {"ok": True, "id": eid}
    name = str(body.get("capability") or "")
    if name and "." not in name:
        name = "%s.%s" % (pid, name)
    return _caps.call("plugin:" + pid, name, body.get("args") if isinstance(body.get("args"), dict) else {}, {})


def draft_token_ok(tok):
    """令牌有效（本小时或上一小时签的）返回任务 id，否则 None。"""
    try:
        tid, sig = str(tok).split(".", 1)
    except ValueError:
        return None
    h = int(time.time() // 3600)
    if any(hmac.compare_digest(sig, _sig(tid, x)) for x in (h, h - 1)):
        return tid
    return None


SDK_JS = r"""/* 工作台页面插件 SDK：WB.call(能力名, 参数) / WB.emit(事件名, payload) → Promise；WB.id 插件 id；WB.preview 是否草稿预览；WB.tabs 顶部子导航；WB.theme 浅/深 */
(function(){
var pm=location.pathname,d=pm.match(/^\/plugin-draft-ui\/[^\/]+\/([a-z][a-z0-9_]{1,31})\//),u=pm.match(/^\/plugin-ui\/([a-z][a-z0-9_]{1,31})\//);
var pre=!!d,id=d?d[1]:(u?u[1]:""),seq=0,wait={};
var tk=document.querySelector('meta[name="wb-plugin-token"]');tk=tk?tk.getAttribute("content"):"";
function err(msg,st,code){var e=new Error(msg||"没成功");e.status=st||0;e.error=code||"";return e}
if(pre)window.addEventListener("message",function(e){var d=e.data;if(!d||d.type!=="wb-result"||!wait[d.seq])return;var w=wait[d.seq];delete wait[d.seq];
 if(d.ok===false)w[1](err(d.error||"没成功",d.status||0));else w[0](d.result)});
function full(n){n=String(n||"");return n.indexOf(".")<0?id+"."+n:n}
function post(path,body){
 return fetch(path,{method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","X-WB":"1","X-WB-Plugin":tk},body:JSON.stringify(body)})
  .then(function(r){return r.json().catch(function(){return{ok:false,msg:"服务器返回 "+r.status}}).then(function(j){
   if(!r.ok||(j&&j.ok===false))throw err(j&&j.msg,r.status,j&&j.error);return j})})}
/* WB.call("list") = 调自己的能力 <id>.list；WB.call("notes.search", {q:"报价"}) = 调别人开放的 read 能力（别人的 write 一律 403，改发事件） */
function call(name,args){var n=full(name);
 if(pre){if(n.indexOf(id+".")!==0&&n!=="calendar.source."+id)return Promise.reject(err("草稿预览里只能调本插件自己的只读能力",403));
  return new Promise(function(ok,bad){var s=++seq;wait[s]=[ok,bad];parent.postMessage({type:"wb-call",seq:s,capability:n,args:args||{}},"*");
  setTimeout(function(){if(wait[s]){delete wait[s];bad(err("超时"))}},35000)})}
 return post("/api/plugin-page/call",{capability:n,args:args||{}})}
/* WB.emit("added", {...}) = 发本插件在 manifest emits 里声明的 <id>.added */
function emit(name,payload,dedupeKey){if(pre)return Promise.reject(err("草稿预览里不能发事件，启用后再试",403));
 return post("/api/plugin-page/emit",{event:full(name),payload:payload||{},dedupe_key:dedupeKey==null?null:String(dedupeKey)})}
/* 统一的页面顶部子导航：和工作台自己的分段切换同一个样子（全站规矩：子页切换放页面顶部，不另做侧栏）。
   写法 <nav class="seg-tabs"><a class="on">概览</a><a>明细</a></nav>，或 WB.tabs(容器, [[key,文字],...], 当前key, 点了回调) */
var th="light";function applyTheme(){th="";try{th=parent.document.documentElement.getAttribute("data-theme")||""}catch(e){}
if(!th)th=(window.matchMedia&&matchMedia("(prefers-color-scheme: dark)").matches)?"dark":"light";
try{document.documentElement.setAttribute("data-wb-theme",th);document.documentElement.style.colorScheme=th;if(window.WB)window.WB.theme=th}catch(e){}}
applyTheme();window.addEventListener("storage",function(e){if(!e.key||e.key==="wbp_theme")applyTheme()});
function css(){if(document.getElementById("wb-sdk-css"))return;var st=document.createElement("style");st.id="wb-sdk-css";
 st.textContent=".seg-tabs{display:flex;gap:2px;width:max-content;max-width:100%;box-sizing:border-box;margin:0 0 14px;padding:3px;border:1px solid rgba(127,127,127,.25);border-radius:11px;background:rgba(127,127,127,.08);overflow-x:auto;scrollbar-width:none}"
 +".seg-tabs::-webkit-scrollbar{display:none}"
 +".seg-tabs>a,.seg-tabs>button{flex:none;padding:6px 16px;border:0;border-radius:8px;background:none;font:inherit;font-size:13px;line-height:1.4;color:inherit;opacity:.72;cursor:pointer;text-decoration:none;white-space:nowrap}"
 +".seg-tabs>a:hover,.seg-tabs>button:hover{opacity:1}"
 +".seg-tabs>.on{opacity:1;background:#fff;color:#0f766e;font-weight:600;box-shadow:0 1px 3px rgba(15,23,42,.1)}"
 +"[data-wb-theme=dark] .seg-tabs>.on{background:rgba(255,255,255,.12);color:#2dd4bf}"
 +"select{color:CanvasText}option,optgroup{background-color:Canvas;color:CanvasText}"
 +"@media(max-width:860px){.seg-tabs{width:100%}.seg-tabs>a,.seg-tabs>button{flex:1 1 0;padding:7px 6px;text-align:center}}";
 (document.head||document.documentElement).appendChild(st)}
css();
function tabs(el,items,cur,pick){if(typeof el==="string")el=document.querySelector(el);if(!el)return null;
 var nav=document.createElement("nav");nav.className="seg-tabs";nav.setAttribute("role","tablist");
 (items||[]).forEach(function(it){var k=Array.isArray(it)?it[0]:it.key,t=Array.isArray(it)?it[1]:it.text;if(t==null||t==="")return;
  var b=document.createElement("button");b.type="button";b.textContent=String(t);b.setAttribute("role","tab");
  function on(x){Array.prototype.forEach.call(nav.children,function(c){c.classList.toggle("on",c===x);c.setAttribute("aria-selected",c===x?"true":"false")})}
  if(k===cur)on(b);b.addEventListener("click",function(){on(b);if(typeof pick==="function")try{pick(k)}catch(e){console.error(e)}});nav.appendChild(b)});
 el.innerHTML="";el.appendChild(nav);if(!nav.querySelector(".on")&&nav.firstChild){nav.firstChild.classList.add("on");nav.firstChild.setAttribute("aria-selected","true")}
 return nav}
/* 交给 Agent（平台通用弹窗，2026-11-27）：WB.askAgent({objects:[{type,id,name,summary}], text, templates:[[名,指令]], title})
   → Promise<{ok,conv,msg_id,objects,agent_name} | null(取消)>。弹窗开在工作台页面上（同源 parent 的 WBHandoff），
   拿不到时在本页加载 /static/wb-handoff.js；草稿预览（沙箱、无登录态）里直接拒绝。插件 id 自动带上。 */
var HV="20261202h5",CV="20261204sel2";
function askAgent(o){o=o||{};if(pre)return Promise.reject(new Error("草稿预览里不能交给 Agent，启用后再试"));
 var opts={plugin:id,objects:o.objects||[],text:o.text||"",templates:o.templates||[],title:o.title||"",agent:o.agent||"",onDone:o.onDone};
 var P=null;try{if(parent&&parent!==window&&parent.WBHandoff)P=parent.WBHandoff}catch(e){}
 if(!P&&window.WBHandoff)P=window.WBHandoff;
 if(P)return Promise.resolve(P.open(opts));
 function js(src,cb){var s=document.createElement("script");s.src=src;s.onload=function(){cb(true)};s.onerror=function(){cb(false)};
  (document.head||document.documentElement).appendChild(s)}
 return new Promise(function(ok,bad){var no=function(){bad(new Error("弹窗没加载上"))};
  var go=function(){js("/static/wb-handoff.js?v="+HV,function(y){y&&window.WBHandoff?ok(window.WBHandoff.open(opts)):no()})};
  window.WBC?go():js("/static/wb-common.js?v="+CV,function(y){y?go():no()})})}
window.WB={id:id,preview:pre,call:call,emit:emit,tabs:tabs,theme:th,askAgent:askAgent};
/* 内容实际高度（不是 iframe 视口高度），让外面的 iframe 跟着内容伸缩 */
function h(){try{var b=document.body;if(!b)return;var cs=getComputedStyle(b),r=b.getBoundingClientRect();
 parent.postMessage({type:"wb-height",h:Math.ceil(r.bottom+(parseFloat(cs.marginBottom)||0)+window.scrollY)},"*")}catch(e){}}
window.addEventListener("load",h);if(window.ResizeObserver){var ro=new ResizeObserver(h);document.addEventListener("DOMContentLoaded",function(){ro.observe(document.body)});if(document.body)ro.observe(document.body)}else setInterval(h,1000);
})();"""
