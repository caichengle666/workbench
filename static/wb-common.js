/* 前端公共库 WBC（2026-11-28）：各页面原来各写一份的小函数收在这里。ES5，无依赖，全站外壳 head 同步加载一次。
 * 和页面插件 SDK（window.WB：WB.call / WB.askAgent …）是两回事：WB 只在 /plugin-ui/ 页面插件里，WBC 是工作台自己页面用的工具。
 * 公开分享页（/n/<token>）不加载本文件。
 *   WBC.esc(s) / WBC.escAttr(s)   转义 & < > " '（null/undefined → ""），文本和属性值都能用
 *   WBC.toast(text, opts)         轻提示；opts {id, cls, ms, err}，同一个 id 复用一个元素
 *   WBC.api(method, url, body, opts) → Promise<JSON>；自动带 X-WB:1 和 same-origin 凭据；
 *       非 2xx / 不是 JSON / 断网 → reject Error{status, message, data}；opts.strict 时 JSON 的 ok!==true 也 reject；
 *       opts.soft 时从不 reject：能解析就给 JSON（不管状态码），否则 {ok:false,msg,status}；opts.fail / opts.net 改默认错误文字；opts.cache
 *   WBC.post(url, body, opts)     = api("POST", url, body || {}, opts)
 *   WBC.xhr(method, url, body, cb, opts) 回调式（要 abort / 原始字节上传时用）：cb(json 或 {ok:false,msg}, status)，返回 XHR；
 *       POST 才带 Content-Type（opts.ctype，默认 JSON）和 X-WB；opts.raw 时 body 原样发
 *   WBC.two(n) 补零两位；WBC.ymd(d) "YYYY-MM-DD"；WBC.hm(d) "HH:MM"（d 省略 = 现在，浏览器本地时间 = 设备系统时间）
 *   WBC.devTz()                   {tz: IANA 名或 "", offset: 分钟，东为正}；页面载入时自动报给 POST /api/device-tz（2026-12-06，见文件末尾）
 *   —— 下拉列表（2026-12-04）—— 自动生效：桌面鼠标点单选 <select> 弹毛玻璃列表（跟主题、透壁纸），选了照常 input/change；要原生列表的 select 加 data-native
 *   —— 实时更新（2026-12-02，docs/PLUGIN_DEV.md §20）——
 *   WBC.onData(types, fn)         别处（Agent、联动规则、撤销、另一台设备 / 标签页、后台任务）改了数据时回调 fn(changes)；
 *       types 为 "*" 或数组（["todo","calendar"]，"plugin:*" 前缀匹配）；changes = [{type, id, by, seq, reset?}]，
 *       同一批 300ms–1s 内合并成一次；本标签页自己改的不回调；服务器重启 / 断太久时来一条 {type:"all", reset:true}，要全量重读。返回取消函数
 *   WBC.clientId()                本标签页的 id；WBC.api / WBC.xhr 和本页的 fetch / XMLHttpRequest 发同源写请求时自动带请求头 X-WB-Client
 *   WBC.staleBar(host, opts)      「这条刚被 X 改过 · 载入最新」提示条，插在 host 最前面；opts {text, action, onAction, onClose, key}；opts 为 null 时收起 host 里的提示条
 *   WBC.byText(changes)           谁改的：「Agent「小周」」/「联动「规则名」」/ ""（自己在别的页面或设备上改的）
 *   整个标签页只开一条连接 GET /api/changes/stream（SSE），由最顶层同源、加载了本文件的窗口（播放器外壳）负责，
 *   同源 iframe 里的页面向它登记、由它转发；页面看不见时断开，回来带 since 补发；断线指数退避，SSE 被代理缓冲时改用长轮询。
 *   也照旧在 window 上派发 wb-data-change（detail {source:"live", type, id, types, changes}），收到的 wb-data-change（如撤销）也会转给 onData。 */
(function () {
  if (window.WBC) { return; }
  var MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return MAP[c]; }); }

  var TOAST_CSS = "position:fixed;left:50%;bottom:calc(84px + env(safe-area-inset-bottom));transform:translateX(-50%);z-index:2147483000;" +
    "max-width:86vw;padding:8px 14px;border-radius:10px;background:rgba(15,23,42,.9);color:#fff;font-size:13px;pointer-events:none;transition:opacity .2s;";
  function toast(text, opts) {
    opts = opts || {};
    var id = opts.id || "wbcToast", cls = opts.cls || "", el = document.getElementById(id);
    if (!el) {
      el = document.createElement("div"); el.id = id; el.setAttribute("role", "status");
      if (!cls) { el.style.cssText = TOAST_CSS + "opacity:0"; }
      document.body.appendChild(el);
    }
    el.textContent = text;
    if (cls) { el.className = cls + " show" + (opts.err ? " err" : ""); } else { el.style.opacity = "1"; el.style.background = opts.err ? "rgba(185,28,28,.92)" : "rgba(15,23,42,.9)"; }
    clearTimeout(el._t);
    el._t = setTimeout(function () { if (cls) { el.className = cls; } else { el.style.opacity = "0"; } }, opts.ms || 2600);
    return el;
  }

  function fail(status, msg, data) { var e = new Error(msg); e.status = status; e.data = data; return e; }
  function api(method, url, body, opts) {
    opts = opts || {};
    var o = { method: method || "GET", credentials: "same-origin", headers: { "X-WB": "1" } };
    if (o.method !== "GET") { o.headers["X-WB-Client"] = clientId(); }   // 写请求带上本标签页 id：服务器广播变更时本页不重复刷新
    if (opts.cache) { o.cache = opts.cache; }
    if (body != null) { o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(body); }
    var net = opts.net || "网络不通";
    return fetch(url, o).then(function (r) {
      return r.text().then(function (t) {
        var j = null; try { j = JSON.parse(t); } catch (e) {}
        if (opts.soft) { return j != null ? j : { ok: false, msg: "服务器返回 " + r.status, status: r.status }; }
        if (j == null) { throw fail(r.status, "服务器返回 " + r.status, null); }
        if (!r.ok || (opts.strict && (!j || j.ok !== true))) { throw fail(r.status, (j && j.msg) || opts.fail || ("服务器返回 " + r.status), j); }
        return j;
      });
    }, function () {
      if (opts.soft) { return { ok: false, msg: net, status: 0 }; }
      throw fail(0, net, null);
    });
  }
  function post(url, body, opts) { return api("POST", url, body == null ? {} : body, opts); }

  function xhr(method, url, body, cb, opts) {
    opts = opts || {};
    var x = new XMLHttpRequest();
    x.open(method, url);
    if (method === "POST") { x.setRequestHeader("Content-Type", opts.ctype || "application/json"); x.setRequestHeader("X-WB", "1"); }
    x.onload = function () { var r = null; try { r = JSON.parse(x.responseText); } catch (e) {} cb(r || { ok: false, msg: "服务器返回 " + x.status }, x.status); };
    x.onerror = function () { cb({ ok: false, msg: opts.net || "网络不通", net: true }, 0); };
    x.send(opts.raw ? body : (body ? JSON.stringify(body) : null));
    return x;
  }

  function two(n) { return n < 10 ? "0" + n : "" + n; }
  function ymd(d) { d = d || new Date(); return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate()); }
  function hm(d) { d = d || new Date(); return two(d.getHours()) + ":" + two(d.getMinutes()); }

  /* ================= 实时更新（2026-12-02）================= */
  var LIVE_V = 1, DEBOUNCE = 350, MAX_WAIT = 1000, RECENT_MAX = 200, HELLO_WAIT = 10000;
  var hasDoc = typeof document !== "undefined" && document && typeof document.addEventListener === "function";
  function rid() {
    var a = "", c = "abcdefghijklmnopqrstuvwxyz0123456789", buf = null, i;
    try { if (window.crypto && window.crypto.getRandomValues) { buf = new Uint8Array(16); window.crypto.getRandomValues(buf); } } catch (e) { buf = null; }
    for (i = 0; i < 16; i++) { a += c.charAt((buf ? buf[i] : Math.floor(Math.random() * 256)) % 36); }
    return a;
  }
  function sameOrigin(u) {
    u = String(u == null ? "" : u);
    if (/^[a-z][a-z0-9+.\-]*:/i.test(u) || u.slice(0, 2) === "//") {
      var o = ""; try { o = location.protocol + "//" + location.host; } catch (e) { return false; }
      return u === o || u.indexOf(o + "/") === 0 || u.indexOf(o + "?") === 0;
    }
    return true;   // 相对地址
  }
  function json(t) { try { return JSON.parse(t); } catch (e) { return null; } }

  /* --- 连接（hub）：只在最顶层同源窗口里真正工作；下层 frame 的 WBC 找到它就向它登记 --- */
  function makeHub() {
    var H = { v: LIVE_V, cid: rid(), clients: [], n: 0, epoch: "", seq: null, recent: [], es: null, px: null, mode: "sse",
      fails: 0, noHello: 0, timer: 0, helloT: 0, hideT: 0, paused: false, stopped: 0 };
    function hidden() { try { return !!document.hidden; } catch (e) { return false; } }
    function send(msg, only) {
      var s = JSON.stringify(msg), keep = [];
      for (var i = 0; i < H.clients.length; i++) {
        var c = H.clients[i], dead = false;
        if (only && c !== only) { keep.push(c); continue; }
        try { if (!c.win || c.win.closed) { dead = true; } else { c.deliver(s); } } catch (e) { dead = true; }
        if (!dead) { keep.push(c); }
      }
      H.clients = keep;
    }
    function got(d) {
      if (!d) { return; }
      if (d.reset) { H.epoch = d.epoch || H.epoch; H.seq = d.seq; H.recent = []; send({ reset: true }); return; }
      if (typeof d.seq !== "number" || (H.seq != null && d.seq <= H.seq)) { return; }
      H.seq = d.seq; H.recent.push(d); if (H.recent.length > RECENT_MAX) { H.recent.shift(); }
      send({ changes: [d] });
    }
    function drop() {
      clearTimeout(H.helloT); H.helloT = 0;
      if (H.es) { try { H.es.close(); } catch (e) {} H.es = null; }
      if (H.px) { var x = H.px; H.px = null; try { x.abort(); } catch (e) {} }
    }
    function sinceQ() { return H.seq != null ? "since=" + H.seq + (H.epoch ? "&epoch=" + encodeURIComponent(H.epoch) : "") : ""; }
    function retry(ms) {
      clearTimeout(H.timer);
      var base = ms != null ? ms : (H.fails <= 1 ? 1000 : Math.min(30000, 1000 * Math.pow(2, H.fails - 1)));
      H.timer = setTimeout(connect, Math.round(base * (0.8 + Math.random() * 0.4)));
    }
    function probe() {   // SSE 连不上好几次：看看服务器怎么说（401 退出登录了就歇着，200 说明 SSE 被拦，改长轮询）
      var x = new XMLHttpRequest();
      x.open("GET", "/api/changes?wait=0" + (sinceQ() ? "&" + sinceQ() : ""));
      x.setRequestHeader("X-WB", "1");
      x.onload = function () {
        if (x.status === 200) { H.mode = "poll"; H.fails = 0; var d = json(x.responseText); if (d && d.ok) { take(d); } retry(0); }
        else if (x.status === 401 || x.status === 403) { H.stopped = 1; retry(60000); }
        else { retry(); }
      };
      x.onerror = function () { retry(); };
      x.send();
    }
    function take(d) {   // 长轮询 / 探测的结果
      if (d.reset) { got({ reset: true, epoch: d.epoch, seq: d.seq }); return; }
      if (H.seq == null) { H.seq = d.seq; H.epoch = d.epoch; }
      H.epoch = d.epoch || H.epoch;
      for (var i = 0; i < (d.items || []).length; i++) { got(d.items[i]); }
    }
    function poll() {
      var x = new XMLHttpRequest(); H.px = x;
      x.open("GET", "/api/changes?wait=" + (H.seq == null ? 0 : 25) + (sinceQ() ? "&" + sinceQ() : ""));
      x.setRequestHeader("X-WB", "1");
      x.timeout = 40000;
      x.onload = function () {
        if (H.px !== x) { return; }
        H.px = null;
        var d = json(x.responseText);
        if (x.status === 200 && d && d.ok && d.busy) { H.fails = 0; retry(5000 + Math.floor(Math.random() * 5000)); return; }   // 满员：退避 5～10 秒，加随机抖动免得多个标签页同时回来（L5）
        if (x.status === 200 && d && d.ok) { H.fails = 0; take(d); retry(200); return; }
        H.fails++;
        if (x.status === 401) { H.stopped = 1; retry(60000); return; }
        retry();
      };
      x.onerror = x.ontimeout = function () { if (H.px !== x) { return; } H.px = null; H.fails++; retry(); };
      x.send();
    }
    function connect() {
      clearTimeout(H.timer);
      if (H.es || H.px || !H.clients.length || H.paused) { return; }
      H.stopped = 0;
      if (H.mode === "poll" || !window.EventSource) { poll(); return; }
      if (H.fails >= 3) { H.fails = 0; probe(); return; }
      var es;
      try { es = new window.EventSource("/api/changes/stream" + (sinceQ() ? "?" + sinceQ() : "")); } catch (e) { H.mode = "poll"; poll(); return; }
      H.es = es;
      H.helloT = setTimeout(function () {   // 连上了却一直没收到 hello：多半被代理缓冲了，两次以后改长轮询
        if (H.es !== es) { return; }
        H.noHello++; drop(); if (H.noHello >= 2) { H.mode = "poll"; } retry(0);
      }, HELLO_WAIT);
      es.addEventListener("hello", function (e) {
        if (H.es !== es) { return; }
        clearTimeout(H.helloT); H.helloT = 0; H.fails = 0; H.noHello = 0;
        var d = json(e.data) || {};
        if (H.seq == null) { H.seq = d.seq; }
        H.epoch = d.epoch || H.epoch;
      });
      es.addEventListener("kicked", function () {
        if (H.es !== es) { return; }
        H.mode = "poll"; H.fails = 0; H.noHello = 0; drop(); retry(0);
      });
      es.onmessage = function (e) { if (H.es === es) { got(json(e.data)); } };
      es.onerror = function () { if (H.es !== es) { return; } drop(); H.fails++; retry(); };
    }
    H.attach = function (win, deliver, epoch, seq) {
      var c = { id: ++H.n, win: win, deliver: deliver };
      H.clients.push(c);
      if (typeof seq === "number" && epoch) {
        if (H.seq == null && !H.es && !H.px) { H.epoch = epoch; H.seq = seq; }   // 还没连：从出页那一刻补发
        else if (epoch === H.epoch) {   // 已经连着：把出页之后、登记之前收到的补给它
          var miss = [];
          for (var i = 0; i < H.recent.length; i++) { if (H.recent[i].seq > seq) { miss.push(H.recent[i]); } }
          if (miss.length) { send({ changes: miss }, c); }
          else if (H.recent.length && H.recent[0].seq > seq + 1) { send({ reset: true }, c); }
        }
      }
      connect();
      return c.id;
    };
    H.detach = function (id) {
      var keep = [];
      for (var i = 0; i < H.clients.length; i++) { if (H.clients[i].id !== id) { keep.push(H.clients[i]); } }
      H.clients = keep;
      if (!keep.length) { drop(); clearTimeout(H.timer); }
    };
    if (hasDoc) {
      document.addEventListener("visibilitychange", function () {
        clearTimeout(H.hideT);
        if (hidden()) { H.hideT = setTimeout(function () { H.paused = true; drop(); clearTimeout(H.timer); }, 2000); }
        else { H.paused = false; H.fails = 0; if (!H.es && !H.px) { connect(); } }
      });
      window.addEventListener("online", function () { if (!H.es && !H.px && !H.paused) { H.fails = 0; connect(); } });
      H.paused = hidden();
    }
    return H;
  }
  var HUB = null;
  function hub() {
    if (HUB) { return HUB; }
    var w = window, top = null;
    try {
      while (w.parent && w.parent !== w) {
        w = w.parent;
        var L = w.WBC && w.WBC._live;
        if (L && L.v === LIVE_V && typeof L.attach === "function") { top = L; }
      }
    } catch (e) {}
    HUB = top || LIVE;
    return HUB;
  }
  function clientId() { try { return hub().cid; } catch (e) { return LIVE.cid; } }

  /* --- 本页：订阅、合并、跳过自己改的 --- */
  var subs = [], Q = [], qFirst = 0, qT = 0, mineId = 0, attached = false;
  function match(types, t) {
    if (types === "*" || t === "all") { return true; }
    for (var i = 0; i < types.length; i++) {
      var x = types[i];
      if (x === t || (x.charAt(x.length - 1) === "*" && t.indexOf(x.slice(0, -1)) === 0)) { return true; }
    }
    return false;
  }
  function flush() {
    qT = 0; qFirst = 0;
    var list = Q, seen = {}, uniq = [], live = [], i;
    Q = [];
    for (i = 0; i < list.length; i++) {
      var k = list[i].type + "\n" + list[i].id + "\n" + (list[i].reset ? 1 : 0);
      if (seen[k]) { continue; } seen[k] = 1; uniq.push(list[i]);
      if (!list[i].local) { live.push(list[i]); }
    }
    for (i = 0; i < subs.length; i++) {
      var s = subs[i], hit = [];
      for (var j = 0; j < uniq.length; j++) { if (match(s.types, uniq[j].type)) { hit.push(uniq[j]); } }
      if (hit.length) { try { s.fn(hit); } catch (e) { try { console.error("[WBC.onData]", e); } catch (e2) {} } }
    }
    if (live.length && hasDoc) {   // 兼容：没改用 onData 的模块照旧听 window 上的 wb-data-change
      var types = [];
      for (i = 0; i < live.length; i++) { if (types.indexOf(live[i].type) < 0) { types.push(live[i].type); } }
      var detail = { source: "live", type: live[0].type, id: live.length === 1 ? live[0].id : "", types: types, changes: live }, ev;
      try { ev = new CustomEvent("wb-data-change", { detail: detail }); }
      catch (e) { try { ev = document.createEvent("CustomEvent"); ev.initCustomEvent("wb-data-change", false, false, detail); } catch (e2) { ev = null; } }
      if (ev) { try { window.dispatchEvent(ev); } catch (e3) {} }
    }
  }
  function enqueue(c) {
    Q.push(c);
    var now = new Date().getTime();
    if (!qFirst) { qFirst = now; }
    clearTimeout(qT);
    qT = setTimeout(flush, Math.max(0, Math.min(DEBOUNCE, qFirst + MAX_WAIT - now)));
  }
  function deliver(s) {
    var m = json(s), me = clientId(), i;
    if (!m) { return; }
    if (m.reset) { enqueue({ type: "all", id: "", by: "", reset: true }); return; }
    for (i = 0; i < (m.changes || []).length; i++) {
      var c = m.changes[i];
      if (!c || !c.type || (c.origin && c.origin === me)) { continue; }   // 本标签页自己改的：页面自己已经更新过了
      enqueue({ type: String(c.type), id: String(c.id || ""), by: String(c.by || ""), seq: c.seq, at: c.at });
    }
  }
  function pageSeq() {
    try {
      var m = document.querySelector('meta[name="wb-changes"]'), v = m ? String(m.getAttribute("content") || "") : "";
      var p = /^([0-9a-z]{1,40})\.([0-9]{1,15})$/.exec(v);
      return p ? { epoch: p[1], seq: parseInt(p[2], 10) } : null;
    } catch (e) { return null; }
  }
  function attach() {
    if (attached || !hasDoc) { return; }
    attached = true;
    var ps = pageSeq();
    try { mineId = hub().attach(window, deliver, ps && ps.epoch, ps && ps.seq); }
    catch (e) { HUB = LIVE; try { mineId = LIVE.attach(window, deliver, ps && ps.epoch, ps && ps.seq); } catch (e2) { attached = false; } }
  }
  function onData(types, fn) {
    if (typeof fn !== "function") { return function () {}; }
    var s = { types: types === "*" ? "*" : (Object.prototype.toString.call(types) === "[object Array]" ? types.slice() : [String(types)]), fn: fn };
    subs.push(s);
    attach();
    return function () { for (var i = 0; i < subs.length; i++) { if (subs[i] === s) { subs.splice(i, 1); return; } } };
  }
  function byText(list) {
    for (var i = 0; i < (list || []).length; i++) { if (list[i] && list[i].by) { return list[i].by.indexOf("联动") === 0 ? list[i].by : "「" + list[i].by + "」"; } }
    return "";
  }

  /* --- 「刚被改过」提示条 --- */
  var STALE_CSS = ".wbc-stale{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin:0 0 10px;padding:8px 10px 8px 12px;border-radius:10px;" +
    "background:#fef3c7;color:#713f12;border:1px solid #f59e0b;font-size:13px;line-height:1.45;box-sizing:border-box;max-width:100%}" +
    ".wbc-stale span{flex:1 1 180px;min-width:0;overflow-wrap:anywhere}" +
    ".wbc-stale button{font:inherit;font-size:13px;border:0;border-radius:8px;cursor:pointer;min-height:30px}" +
    ".wbc-stale .wbc-st-go{background:#92400e;color:#fff;padding:4px 12px;font-weight:600}" +
    ".wbc-stale .wbc-st-x{background:transparent;color:#713f12;padding:4px 8px}" +
    ".wbc-stale button:focus-visible{outline:2px solid #1d4ed8;outline-offset:2px}" +
    "html[data-theme=dark] .wbc-stale{background:#3b2a06;color:#fde68a;border-color:#b45309}" +
    "html[data-theme=dark] .wbc-stale .wbc-st-go{background:#fbbf24;color:#1c1917}" +
    "html[data-theme=dark] .wbc-stale .wbc-st-x{color:#fde68a}";
  function staleBar(host, opts) {
    if (!host || !hasDoc) { return null; }
    if (!opts) {   // 收起 host 里的提示条
      for (var i = host.children.length - 1; i >= 0; i--) { if (/(^| )wbc-stale( |$)/.test(host.children[i].className)) { host.removeChild(host.children[i]); } }
      return null;
    }
    var key = opts.key || "wbc", old = null;
    for (var j = 0; j < host.children.length; j++) { if (host.children[j].getAttribute("data-k") === key && /(^| )wbc-stale( |$)/.test(host.children[j].className)) { old = host.children[j]; } }
    if (!document.getElementById("wbcStaleCss")) {
      var st = document.createElement("style"); st.id = "wbcStaleCss"; st.textContent = STALE_CSS; (document.head || document.body).appendChild(st);
    }
    var el = old || document.createElement("div");
    el.className = "wbc-stale"; el.setAttribute("role", "status"); el.setAttribute("data-k", key);
    el.textContent = "";
    var tx = document.createElement("span"), go = document.createElement("button"), x = document.createElement("button");
    tx.textContent = opts.text || "这条刚在别处改过";
    go.type = "button"; go.className = "wbc-st-go"; go.textContent = opts.action || "载入最新";
    x.type = "button"; x.className = "wbc-st-x"; x.textContent = "✕"; x.setAttribute("aria-label", "先不管"); x.title = "先不管";
    go.onclick = function () { if (el.parentNode) { el.parentNode.removeChild(el); } if (opts.onAction) { opts.onAction(); } };
    x.onclick = function () { if (el.parentNode) { el.parentNode.removeChild(el); } if (opts.onClose) { opts.onClose(); } };
    el.appendChild(tx); el.appendChild(go); el.appendChild(x);
    if (!old) { host.insertBefore(el, host.firstChild); }
    return el;
  }

  /* --- 本页的 fetch / XMLHttpRequest 同源写请求统一带 X-WB-Client（模块里直接写 fetch 的也算上） --- */
  function withClient(h) {
    var id = clientId(), k;
    if (!h) { return { "X-WB-Client": id }; }
    if (typeof h.set === "function" && typeof h.has === "function") { if (!h.has("X-WB-Client")) { try { h = new h.constructor(h); h.set("X-WB-Client", id); } catch (e) {} } return h; }
    if (Object.prototype.toString.call(h) === "[object Array]") { return h.concat([["X-WB-Client", id]]); }
    var o = {}; for (k in h) { if (Object.prototype.hasOwnProperty.call(h, k)) { o[k] = h[k]; } }
    for (k in o) { if (k.toLowerCase() === "x-wb-client") { return o; } }
    o["X-WB-Client"] = id; return o;
  }
  if (hasDoc && typeof window.fetch === "function" && !window.fetch.__wbc) {
    var rawFetch = window.fetch, wrapped = function (input, init) {
      try {
        var m = String((init && init.method) || "GET").toUpperCase();
        if (typeof input === "string" && m !== "GET" && m !== "HEAD" && sameOrigin(input)) {
          var o = {}, k; for (k in init) { if (Object.prototype.hasOwnProperty.call(init, k)) { o[k] = init[k]; } }
          o.headers = withClient(init.headers); init = o;
        }
      } catch (e) {}
      return rawFetch.call(this, input, init);
    };
    wrapped.__wbc = 1;
    window.fetch = wrapped;
  }
  if (hasDoc && window.XMLHttpRequest && window.XMLHttpRequest.prototype && !window.XMLHttpRequest.prototype.__wbc) {
    var XP = window.XMLHttpRequest.prototype, rawOpen = XP.open, rawSend = XP.send;
    XP.open = function (m, u) { try { var mm = String(m || "").toUpperCase(); this.__wbcW = mm !== "GET" && mm !== "HEAD" && sameOrigin(u); } catch (e) { this.__wbcW = false; } return rawOpen.apply(this, arguments); };
    XP.send = function () { if (this.__wbcW) { try { this.setRequestHeader("X-WB-Client", clientId()); } catch (e) {} } return rawSend.apply(this, arguments); };
    XP.__wbc = 1;
  }

  var LIVE = makeHub();
  if (hasDoc) {
    // 页面自己发的 wb-data-change（如撤销成功）也转给 onData；自己转发出去的（source:"live"）不再收
    window.addEventListener("wb-data-change", function (e) {
      var d = (e && e.detail) || {};
      if (d.source === "live") { return; }
      enqueue({ type: String(d.type || "all"), id: String(d.id || ""), by: "", local: true });
    });
    window.addEventListener("pagehide", function () { if (attached) { try { hub().detach(mineId); } catch (e) {} attached = false; } });
    window.addEventListener("pageshow", function (e) { if (e && e.persisted && subs.length) { attach(); } });
    // 外壳 iframe 里的工作台页面一出来就登记（这样只听 wb-data-change 的老模块也能收到）；顶层外壳自己没有页面内容，等下层来登记
    if (!window.__wbHost) { try { if (window.parent && window.parent !== window) { attach(); } else if (document.querySelector('meta[name="wb-changes"]')) { attach(); } } catch (e) {} }
  }


  // —— 下拉列表（2026-12-04，用户反馈：原生 <select> 展开是系统深色实心底，和壁纸 / 毛玻璃主题不搭）——
  // 桌面（鼠标）上接管所有单选 <select> 的展开列表：按钮仍是原生 select（宽度、样式、表单、键盘都不变），
  // 鼠标按下时不弹系统列表，改弹半透明毛玻璃列表（透出壁纸）；选中 / 悬停保持原来的浅蓝。选了以后照常触发 input + change。
  // 不接管：触屏（手机系统选择器本来就好用）、multiple / size>1、disabled、带 data-native 的 select。
  // 列表放进 top layer（popover），模态 <dialog> 里、带 3D 变换的弹窗里也能正常显示；不支持 popover 的浏览器用 position:fixed。
  function selInit() {
    if (window.__wbSel || typeof document === "undefined" || !document.addEventListener || !document.createElement) { return; }
    var root = document.head || document.documentElement;
    if (!root || !root.appendChild) { return; }   // 非浏览器环境（单元测试的假 document）不接管
    window.__wbSel = 1;
    var fine = window.matchMedia && matchMedia("(hover:hover) and (pointer:fine)");
    var css = ".wb-sel-menu{position:fixed;inset:auto;margin:0;box-sizing:border-box;padding:4px;border:1px solid rgba(148,163,184,.35);border-radius:10px;" +
      "background:rgba(255,255,255,.72);color:#1e293b;-webkit-backdrop-filter:blur(18px) saturate(1.4);backdrop-filter:blur(18px) saturate(1.4);" +
      "box-shadow:0 12px 32px rgba(15,23,42,.22);overflow:auto;overscroll-behavior:contain;z-index:2147483600;font:13px/1.35 -apple-system,BlinkMacSystemFont,'Microsoft YaHei',sans-serif;outline:none}" +
      "[data-theme=dark] .wb-sel-menu{background:rgba(71,85,105,.5);color:#f1f5f9;border-color:rgba(203,213,225,.22);box-shadow:0 12px 32px rgba(0,0,0,.35)}" +
      ".wb-sel-menu .wb-sel-o{padding:6px 10px;border-radius:6px;cursor:default;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}" +
      ".wb-sel-menu .wb-sel-g{padding:6px 10px 2px;font-size:11.5px;font-weight:600;opacity:.7}.wb-sel-menu .wb-sel-g~.wb-sel-o{padding-left:18px}" +
      ".wb-sel-menu .wb-sel-o.on{background:rgba(147,197,253,.45)}" +
      ".wb-sel-menu .wb-sel-o.cur{background:#93c5fd;color:#0f172a}" +
      ".wb-sel-menu .wb-sel-o.dis{opacity:.45}" +
      // 收起态（2026-12-04 用户定：全站统一）：半透明底 + 细边 + 自绘小箭头（currentColor，亮暗主题、插件页都跟字色走）；
      // 选择器带三个 :not，压过各页「.xx select」的实心底；只改颜色和箭头，不动宽高、字号、边框粗细。
      "select:not([multiple]):not([size]):not([data-native]){-webkit-appearance:none;-moz-appearance:none;appearance:none;" +
      "background-color:rgba(255,255,255,.55);border-color:rgba(148,163,184,.45);padding-right:24px;-webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);" +
      "background-image:linear-gradient(45deg,transparent 50%,currentColor 50%),linear-gradient(135deg,currentColor 50%,transparent 50%);" +
      "background-position:calc(100% - 13px) 50%,calc(100% - 9px) 50%;background-size:4px 4px,4px 4px;background-repeat:no-repeat}" +
      "[data-theme=dark] select:not([multiple]):not([size]):not([data-native]){background-color:rgba(15,23,42,.5);border-color:rgba(203,213,225,.24)}" +
      "select:not([multiple]):not([size]):not([data-native]):hover:not(:disabled){border-color:#93c5fd}" +
      "select:not([multiple]):not([size]):not([data-native]):focus-visible{border-color:#93c5fd;outline:none}" +
      "select:not([multiple]):not([size]):not([data-native]):disabled{opacity:.55}";
    var st = document.createElement("style"); st.id = "wbSelCss"; st.textContent = css;
    root.appendChild(st);
    var open = null;   // {sel, menu, items, idx}
    function close(refocus) {
      if (!open) { return; }
      var o = open; open = null;
      try { if (o.menu.hidePopover && o.menu.matches(":popover-open")) { o.menu.hidePopover(); } } catch (e) {}
      if (o.menu.parentNode) { o.menu.parentNode.removeChild(o.menu); }
      if (refocus) { try { o.sel.focus(); } catch (e) {} }
    }
    function hi(i, scroll) {
      if (!open) { return; }
      for (var k = 0; k < open.items.length; k++) { open.items[k].el.className = open.items[k].el.className.replace(/ ?\bon\b/g, ""); }
      open.idx = i;
      if (i >= 0 && open.items[i]) { open.items[i].el.className += " on"; if (scroll) { try { open.items[i].el.scrollIntoView({ block: "nearest" }); } catch (e) {} } }
    }
    function pick(i) {
      if (!open) { return; }
      var it = open.items[i], sel = open.sel;
      if (!it || it.dis) { return; }
      close(true);
      if (sel.selectedIndex !== it.index) {
        sel.selectedIndex = it.index;
        var ev;
        try { ev = new Event("input", { bubbles: true }); sel.dispatchEvent(ev); ev = new Event("change", { bubbles: true }); sel.dispatchEvent(ev); }
        catch (e) { ev = document.createEvent("HTMLEvents"); ev.initEvent("input", true, false); sel.dispatchEvent(ev); ev = document.createEvent("HTMLEvents"); ev.initEvent("change", true, false); sel.dispatchEvent(ev); }
      }
    }
    function step(d) {
      if (!open) { return; }
      var i = open.idx, n = open.items.length;
      for (var k = 0; k < n; k++) { i = i + d; if (i < 0 || i >= n) { return; } if (!open.items[i].dis) { hi(i, true); return; } }
    }
    function show(sel) {
      close(false);
      var menu = document.createElement("div"), items = [], cur = -1;
      menu.className = "wb-sel-menu"; menu.setAttribute("role", "listbox"); menu.tabIndex = -1;
      var kids = sel.children;
      function addOpt(o, grpDis) {
        if (o.hidden) { return; }
        var d = document.createElement("div"), dis = o.disabled || grpDis;
        d.className = "wb-sel-o" + (dis ? " dis" : "") + (o.selected ? " cur" : "");
        d.setAttribute("role", "option"); d.textContent = o.label || o.text; d.title = o.text;
        var it = { el: d, index: o.index, dis: dis }, n = items.length;
        if (o.selected) { cur = n; }
        d.addEventListener("mousemove", function () { if (!it.dis && open && open.idx !== n) { hi(n, false); } });
        d.addEventListener("click", function () { pick(n); });
        items.push(it); menu.appendChild(d);
      }
      for (var i = 0; i < kids.length; i++) {
        var c = kids[i], tag = (c.tagName || "").toUpperCase();
        if (tag === "OPTION") { addOpt(c, false); }
        else if (tag === "OPTGROUP") {
          var g = document.createElement("div"); g.className = "wb-sel-g"; g.textContent = c.label || ""; menu.appendChild(g);
          for (var j = 0; j < c.children.length; j++) { if ((c.children[j].tagName || "").toUpperCase() === "OPTION") { addOpt(c.children[j], c.disabled); } }
        }
      }
      if (!items.length) { return false; }
      // 防止菜单里的按下 / 点击被页面「点外面就关」的逻辑当成外部点击（背景设置面板、各种浮层）
      ["mousedown", "pointerdown", "click", "mouseup", "touchstart"].forEach(function (t) {
        menu.addEventListener(t, function (e) { e.stopPropagation(); if (t === "mousedown") { e.preventDefault(); } });
      });
      var host = (sel.closest && sel.closest("dialog[open]")) || document.body;
      var pop = typeof menu.showPopover === "function";
      if (pop) { menu.setAttribute("popover", "manual"); }
      host.appendChild(menu);
      if (pop) { try { menu.showPopover(); } catch (e) { pop = false; } }
      var r = sel.getBoundingClientRect(), vw = window.innerWidth, vh = window.innerHeight;
      menu.style.minWidth = Math.max(r.width, 120) + "px"; menu.style.maxWidth = Math.max(160, vw - 16) + "px";
      var below = vh - r.bottom - 8, above = r.top - 8, want = menu.scrollHeight + 2;
      var up = want > below && above > below, room = Math.max(80, Math.min(360, up ? above : below));
      menu.style.maxHeight = room + "px";
      var h = Math.min(want, room), w = menu.offsetWidth;
      menu.style.top = (up ? Math.max(8, r.top - 4 - h) : r.bottom + 4) + "px";
      menu.style.left = Math.max(8, Math.min(r.left, vw - w - 8)) + "px";
      open = { sel: sel, menu: menu, items: items, idx: -1 };
      hi(cur, true);
      return true;
    }
    function eligible(sel) {
      return sel && sel.tagName === "SELECT" && !sel.multiple && !(sel.size > 1) && !sel.disabled && !sel.hasAttribute("data-native") && fine && fine.matches;
    }
    document.addEventListener("mousedown", function (e) {
      var t = e.target;
      if (open && open.menu.contains(t)) { return; }
      if (e.button === 0 && eligible(t)) {
        if (open && open.sel === t) { e.preventDefault(); close(true); return; }
        e.preventDefault();
        try { t.focus({ preventScroll: true }); } catch (x) { try { t.focus(); } catch (y) {} }
        if (!show(t)) { return; }
        return;
      }
      close(false);
    }, true);
    document.addEventListener("keydown", function (e) {
      if (!open) { return; }
      var k = e.key;
      if (k === "Escape" || k === "Tab") { if (k === "Escape") { e.preventDefault(); e.stopPropagation(); } close(k === "Escape"); return; }
      if (k === "ArrowDown") { e.preventDefault(); step(1); return; }
      if (k === "ArrowUp") { e.preventDefault(); step(-1); return; }
      if (k === "Enter" || k === " ") { e.preventDefault(); if (open.idx >= 0) { pick(open.idx); } else { close(true); } }
    }, true);
    window.addEventListener("resize", function () { close(false); });
    window.addEventListener("blur", function () { close(false); });
    document.addEventListener("scroll", function (e) { if (open && !open.menu.contains(e.target)) { close(false); } }, true);
  }
  try { selInit(); } catch (e) {}

  /* ================= 设备时区（2026-12-06）=================
   * 「今天 / 现在」以这台手机 / 电脑的系统时间为准：页面上自己算的日期一律用浏览器本地时间（ymd / hm）；
   * 服务端也要知道（待办到点提醒、日程通知、简报、Agent 的 today、首屏），所以把设备时区报上去：
   * 页面 head 里有 <meta name="wb-tz" content="生效偏移分钟|上次上报的 IANA 名|服务器出页时的今天|1=可重载">，
   * 和本机不一样就 POST /api/device-tz {tz, offset}（offset = -getTimezoneOffset()，东为正）；
   * 服务器真的改了、且出页的「今天」和本机今天不同（首屏按旧时区画的），重载一次本页（sessionStorage 防循环）。 */
  function devTz() {
    var n = "", off = 0;
    try { n = (window.Intl && Intl.DateTimeFormat && Intl.DateTimeFormat().resolvedOptions().timeZone) || ""; } catch (e) { n = ""; }
    try { off = -(new Date().getTimezoneOffset()); } catch (e2) { off = 0; }
    if (typeof off !== "number" || isNaN(off)) { off = 0; }
    return { tz: String(n || "").slice(0, 64), offset: Math.round(off) };
  }
  function ss(k, v) { try { if (v === undefined) { return sessionStorage.getItem(k); } sessionStorage.setItem(k, v); } catch (e) {} return null; }
  function tzSync() {
    if (!hasDoc || !window.fetch || !document.querySelector) { return; }
    var m = document.querySelector('meta[name="wb-tz"]');
    if (!m) { return; }
    var p = String(m.getAttribute("content") || "").split("|"), d = devTz(), today = ymd();
    var same = (parseInt(p[0], 10) === d.offset) && (!d.tz || d.tz === (p[1] || ""));
    if (same) { return; }
    var key = d.tz + "|" + d.offset + "|" + today;
    if (ss("wb_tz_sent") === key) { return; }   /* 本标签页已经报过这一个（服务器存不上时也不反复报） */
    ss("wb_tz_sent", key);
    api("POST", "/api/device-tz", { tz: d.tz, offset: d.offset }, { soft: 1 }).then(function (r) {
      if (!r || !r.ok || !r.changed || p[3] !== "1" || !p[2] || p[2] === today) { return; }
      if (ss("wb_tz_rl") === key) { return; }
      ss("wb_tz_rl", key);
      try { location.reload(); } catch (e) {}
    });
  }
  try { tzSync(); } catch (e) {}

  window.WBC = { esc: esc, escAttr: esc, toast: toast, api: api, post: post, xhr: xhr, two: two, ymd: ymd, hm: hm,
    devTz: devTz, onData: onData, clientId: clientId, staleBar: staleBar, byText: byText, _live: LIVE };
})();
