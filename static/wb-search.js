/* 工作台 · 全局搜索（2026-11-30）
 * 需求：「一个搜索框同时查导图节点、待办、工作记录、聊天和文件，快捷键 Ctrl+K 唤出」。
 * 外壳页（render_shell）在 <head> 加载一次；顶栏的搜索按钮（#wbSearchBtn，手机上只有图标）或 Ctrl+K / ⌘K 唤出。
 * 同源的子 iframe（聊天、指挥中心、页面插件…）在里面按 Ctrl+K 也能唤出：本脚本给它们的 document 挂键盘监听，
 * 页面自己也可以调 parent.WBSearch.open()（跨源的沙箱预览访问不到，忽略）。播放器宿主页把 Ctrl+K 转给本页。
 * 3D 弹窗（WBPop）样式的命令面板：输入防抖 200ms、↑↓ 选择、Enter 打开、Esc 关闭、chip 按类型筛选、最近搜索记在 localStorage。
 * 结果片段是纯文字 + 命中位置（服务端按 Unicode 码位给），这里逐段 WBC.esc 后再包 <mark>，不会注入 HTML。纯 ES5。
 *
 * WBSearch.open({q, from})  打开（可预填）；WBSearch.close()；WBSearch.toggle()；WBSearch.isOpen()
 * WBSearch.hook(win)        给一个同源窗口挂 Ctrl+K（页面插件自己动态建的 iframe 可以调）
 */
(function () {
  if (window.WBSearch) { return; }
  var LS = "wb_search_recent", MAX_RECENT = 8, DEBOUNCE = 200, LIMIT_ALL = 6, LIMIT_ONE = 30;
  var el = {}, st = { open: false, q: "", type: "", seq: 0, req: null, timer: 0, rows: [], active: -1, types: [], counts: {}, from: null, back: null };

  function esc(s) { return window.WBC ? WBC.esc(s) : String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function $(id) { return document.getElementById(id); }

  function css() {
    if ($("wbs-css")) { return; }
    var s = document.createElement("style");
    s.id = "wbs-css";
    s.textContent =
      ".tb-search{cursor:pointer;font:inherit;font-size:12.5px;flex:none;margin-left:6px}.tb-search svg{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:2;stroke-linecap:round}" +
      ".tb-search kbd{font:11px/1 ui-monospace,Menlo,Consolas,monospace;border:1px solid var(--line,#e2e8f0);border-radius:5px;padding:2px 4px;color:var(--muted,#64748b)}" +
      ".tb-search:hover{color:var(--text,#1e293b)}" +
      "@media(max-width:860px){.tb-search{width:34px;height:34px;padding:0;justify-content:center;margin-left:4px}.tb-search svg{width:17px;height:17px}}" +
      ".wbs-mask{position:fixed;inset:0;z-index:9100;display:none;align-items:flex-start;justify-content:center;background:rgba(15,23,42,.42);padding:10vh 16px 16px;box-sizing:border-box}" +
      ".wbs-mask.open{display:flex}" +
      ".wbs-box{--wbs-bg:#fff;--wbs-ink:var(--text,#1e293b);--wbs-mute:var(--muted,#64748b);--wbs-line:var(--line,#e2e8f0);--wbs-soft:#f1f5f9;--wbs-acc:var(--brand,#0f766e);--wbs-on:rgba(15,118,110,.1);" +
      "background:var(--wbs-bg);color:var(--wbs-ink);width:min(640px,100%);max-height:min(72vh,640px);display:flex;flex-direction:column;border-radius:16px;box-shadow:0 24px 64px rgba(15,23,42,.38);overflow:hidden;" +
      "font:14px/1.5 -apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei','Noto Sans CJK SC',sans-serif;box-sizing:border-box}" +
      "[data-theme=dark] .wbs-box{--wbs-bg:#121a2b;--wbs-soft:#1b2538;--wbs-line:rgba(148,163,184,.2);--wbs-on:rgba(45,212,191,.14);--wbs-acc:#2dd4bf}" +
      ".wbs-head{display:flex;align-items:center;gap:8px;padding:10px 12px;border-bottom:1px solid var(--wbs-line)}" +
      ".wbs-head svg{width:18px;height:18px;flex:none;stroke:var(--wbs-mute);fill:none;stroke-width:2;stroke-linecap:round}" +
      ".wbs-in{flex:1;min-width:0;border:0;outline:0;background:transparent;color:var(--wbs-ink);font:inherit;font-size:16px;padding:6px 2px}" +
      ".wbs-in::-webkit-search-cancel-button{display:none}" +
      ".wbs-x{border:0;background:var(--wbs-soft);color:var(--wbs-mute);border-radius:8px;height:30px;padding:0 10px;font:inherit;font-size:12.5px;cursor:pointer;flex:none}" +
      ".wbs-chips{display:flex;gap:6px;padding:8px 12px;border-bottom:1px solid var(--wbs-line);overflow-x:auto;scrollbar-width:none;flex:none}.wbs-chips::-webkit-scrollbar{display:none}" +
      ".wbs-chip{flex:none;border:1px solid var(--wbs-line);background:transparent;color:var(--wbs-mute);border-radius:999px;height:28px;padding:0 11px;font:inherit;font-size:12.5px;cursor:pointer;white-space:nowrap}" +
      ".wbs-chip.on{background:var(--wbs-acc);border-color:var(--wbs-acc);color:#fff}.wbs-chip i{font-style:normal;opacity:.75;margin-left:4px}" +
      ".wbs-st{padding:6px 14px;font-size:12px;color:var(--wbs-mute);min-height:18px;flex:none}.wbs-st.err{color:#dc2626}" +
      ".wbs-list{overflow-y:auto;padding:0 6px 8px;flex:1;min-height:0;overscroll-behavior:contain}" +
      ".wbs-gh{display:flex;align-items:baseline;gap:6px;padding:10px 8px 4px;font-size:12px;font-weight:600;color:var(--wbs-mute)}.wbs-gh small{font-weight:400}" +
      ".wbs-gh button{margin-left:auto;border:0;background:none;color:var(--wbs-acc);font:inherit;font-size:12px;cursor:pointer;padding:0}" +
      ".wbs-it{display:block;padding:8px 10px;border-radius:10px;color:var(--wbs-ink);text-decoration:none;cursor:pointer;scroll-margin:8px}" +
      ".wbs-it:hover{text-decoration:none;background:var(--wbs-soft)}.wbs-it.on{background:var(--wbs-on);box-shadow:inset 3px 0 0 var(--wbs-acc)}" +
      ".wbs-t{display:flex;gap:8px;align-items:baseline}.wbs-t b{flex:1;min-width:0;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
      ".wbs-t time{flex:none;font-size:11.5px;color:var(--wbs-mute)}" +
      ".wbs-s{font-size:12.5px;color:var(--wbs-ink);opacity:.86;margin-top:2px;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;word-break:break-all}" +
      ".wbs-m{font-size:11.5px;color:var(--wbs-mute);margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
      ".wbs-box mark{background:rgba(250,204,21,.45);color:inherit;border-radius:3px;padding:0 1px}[data-theme=dark] .wbs-box mark{background:rgba(250,204,21,.3)}[data-theme=dark] .wbs-chip.on{color:#042f2e}" +
      ".wbs-empty{padding:18px 14px;color:var(--wbs-mute);font-size:13px;text-align:center}" +
      ".wbs-rh{display:flex;align-items:center;padding:10px 8px 4px;font-size:12px;color:var(--wbs-mute)}.wbs-rh button{margin-left:auto;border:0;background:none;color:var(--wbs-mute);font:inherit;font-size:12px;cursor:pointer}" +
      ".wbs-foot{display:flex;gap:14px;padding:7px 14px;border-top:1px solid var(--wbs-line);font-size:11.5px;color:var(--wbs-mute);flex:none}" +
      ".wbs-foot kbd{font:11px/1 ui-monospace,Menlo,Consolas,monospace;border:1px solid var(--wbs-line);border-radius:4px;padding:1px 4px;margin-right:3px}" +
      "@media(max-width:600px){.wbs-mask{padding:0;align-items:stretch}.wbs-box{width:100%;max-height:none;height:100%;height:100dvh;border-radius:0;padding-top:env(safe-area-inset-top)}" +
      ".wbs-foot{display:none}.wbs-it{padding:10px}}";
    document.head.appendChild(s);
  }

  var ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/></svg>';

  function build() {
    if (el.mask) { return; }
    css();
    var m = document.createElement("div");
    m.className = "wbs-mask";
    m.id = "wbsMask";
    m.setAttribute("aria-hidden", "true");
    m.innerHTML =
      '<div class="wbs-box" id="wbsBox" role="dialog" aria-modal="true" aria-label="全局搜索">' +
      '<div class="wbs-head">' + ICON +
      '<input class="wbs-in" id="wbsIn" type="search" autocomplete="off" spellcheck="false" maxlength="200" enterkeyhint="search"' +
      ' placeholder="搜导图、待办、工作记录、聊天、文件…（空格分隔多个词）" role="combobox" aria-expanded="true" aria-controls="wbsList" aria-autocomplete="list">' +
      '<button type="button" class="wbs-x" id="wbsX" aria-label="关闭搜索">取消</button></div>' +
      '<div class="wbs-chips" id="wbsChips" role="tablist" aria-label="按类型筛选"></div>' +
      '<div class="wbs-st" id="wbsSt" role="status" aria-live="polite"></div>' +
      '<div class="wbs-list" id="wbsList" role="listbox" aria-label="搜索结果"></div>' +
      '<div class="wbs-foot"><span><kbd>↑</kbd><kbd>↓</kbd>选择</span><span><kbd>Enter</kbd>打开</span><span><kbd>Esc</kbd>关闭</span><span><kbd>' + (MAC ? "⌘" : "Ctrl") + '</kbd>K 随时唤出</span></div>' +
      '</div>';
    document.body.appendChild(m);
    el = { mask: m, box: $("wbsBox"), input: $("wbsIn"), chips: $("wbsChips"), status: $("wbsSt"), list: $("wbsList") };
    m.addEventListener("mousedown", function (e) { if (e.target === m) { close(); } });
    $("wbsX").addEventListener("click", function () { close(); });
    el.input.addEventListener("input", function () { schedule(); });
    el.input.addEventListener("keydown", onKey);
    el.box.addEventListener("keydown", function (e) { if (e.key === "Escape" || e.key === "Esc") { e.preventDefault(); e.stopPropagation(); close(); } });
    el.chips.addEventListener("click", function (e) {
      var b = e.target.closest && e.target.closest(".wbs-chip");
      if (!b) { return; }
      st.type = b.getAttribute("data-type") || "";
      renderChips();
      run(true);
      el.input.focus();
    });
    el.list.addEventListener("click", onListClick);
    el.list.addEventListener("mousemove", function (e) {
      var a = e.target.closest && e.target.closest("[data-i]");
      if (a) { setActive(+a.getAttribute("data-i"), true); }
    });
  }

  // ------------------------------------------------------------ 最近搜索
  function recent() {
    try { var v = JSON.parse(localStorage.getItem(LS) || "[]"); return Array.isArray(v) ? v.filter(function (x) { return typeof x === "string" && x; }).slice(0, MAX_RECENT) : []; } catch (e) { return []; }
  }
  function remember(q) {
    q = String(q || "").replace(/\s+/g, " ").trim().slice(0, 200);
    if (!q) { return; }
    var r = recent().filter(function (x) { return x !== q; });
    r.unshift(q);
    try { localStorage.setItem(LS, JSON.stringify(r.slice(0, MAX_RECENT))); } catch (e) {}
  }

  // ------------------------------------------------------------ 高亮：服务端给的是 Unicode 码位下标，转成 JS 的 UTF-16 下标
  function cpMap(s) {
    var map = [], i = 0;
    while (i < s.length) {
      map.push(i);
      var c = s.charCodeAt(i);
      i += (c >= 0xD800 && c <= 0xDBFF && i + 1 < s.length) ? 2 : 1;
    }
    map.push(s.length);
    return map;
  }
  function hl(text, marks) {
    text = String(text == null ? "" : text);
    if (!marks || !marks.length) { return esc(text); }
    var map = cpMap(text), n = map.length - 1, out = "", at = 0, k, a, b;
    for (k = 0; k < marks.length; k++) {
      a = parseInt(marks[k] && marks[k][0], 10);
      b = parseInt(marks[k] && marks[k][1], 10);
      if (!(a >= 0 && b > a && b <= n)) { continue; }
      a = map[a];
      b = map[b];
      if (a < at) { continue; }
      out += esc(text.slice(at, a)) + "<mark>" + esc(text.slice(a, b)) + "</mark>";
      at = b;
    }
    return out + esc(text.slice(at));
  }

  function when(it) {
    var now = new Date(), two = function (n) { return (n < 10 ? "0" : "") + n; };
    if (it.date) {
      var p = it.date.split("-");
      return +p[0] === now.getFullYear() ? (+p[1]) + "月" + (+p[2]) + "日" : it.date;
    }
    if (!it.time) { return ""; }
    var d = new Date(it.time * 1000);
    if (d.toDateString() === now.toDateString()) { return two(d.getHours()) + ":" + two(d.getMinutes()); }
    if (d.getFullYear() === now.getFullYear()) { return (d.getMonth() + 1) + "月" + d.getDate() + "日"; }
    return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate());
  }

  // ------------------------------------------------------------ 渲染
  function renderChips() {
    var h = '<button type="button" class="wbs-chip' + (st.type ? "" : " on") + '" data-type="" role="tab" aria-selected="' + (st.type ? "false" : "true") + '">全部</button>';
    for (var i = 0; i < st.types.length; i++) {
      var t = st.types[i], on = t.type === st.type, c = st.counts[t.type];
      h += '<button type="button" class="wbs-chip' + (on ? " on" : "") + '" data-type="' + esc(t.type) + '" role="tab" aria-selected="' + (on ? "true" : "false") + '">' +
        esc(t.label) + (c ? "<i>" + esc(c) + "</i>" : "") + "</button>";
    }
    el.chips.innerHTML = h;
  }

  function setStatus(t, err) { el.status.textContent = t || ""; el.status.className = "wbs-st" + (err ? " err" : ""); }

  function renderRecent() {
    var r = recent();
    st.rows = [];
    if (!r.length) {
      el.list.innerHTML = '<div class="wbs-empty">输入关键词就开始搜；空格分隔多个词表示「都要有」，不区分大小写。</div>';
      setActive(-1);
      return;
    }
    var h = '<div class="wbs-rh">最近搜索<button type="button" data-clear="1">清除</button></div>';
    for (var i = 0; i < r.length; i++) {
      st.rows.push({ recent: r[i] });
      h += '<div class="wbs-it" role="option" id="wbs-o-' + i + '" data-i="' + i + '"><div class="wbs-t"><b>' + esc(r[i]) + "</b></div></div>";
    }
    el.list.innerHTML = h;
    setActive(0);
  }

  function renderResults(d) {
    var h = "", n = 0, i, j, g, it;
    st.rows = [];
    for (i = 0; i < d.groups.length; i++) {
      g = d.groups[i];
      if (!g.items.length) { continue; }
      h += '<div class="wbs-gh" role="presentation">' + esc(g.label) + "<small>" + g.items.length + (g.more ? "+" : "") + " 条</small>" +
        (g.more && !st.type ? '<button type="button" data-more="' + esc(g.type) + '">只看' + esc(g.label) + " →</button>" : "") + "</div>";
      for (j = 0; j < g.items.length; j++) {
        it = g.items[j];
        st.rows.push({ item: it });
        var inner = '<div class="wbs-t"><b>' + hl(it.title, it.title_marks) + "</b><time>" + esc(when(it)) + "</time></div>" +
          (it.snippet ? '<div class="wbs-s">' + hl(it.snippet, it.marks) + "</div>" : "") +
          (it.sub ? '<div class="wbs-m">' + hl(it.sub, it.sub_marks) + "</div>" : "");
        h += it.url ? '<a class="wbs-it" role="option" id="wbs-o-' + n + '" data-i="' + n + '" href="' + esc(it.url) + '">' + inner + "</a>"
          : '<div class="wbs-it" role="option" id="wbs-o-' + n + '" data-i="' + n + '">' + inner + "</div>";
        n++;
      }
    }
    el.list.innerHTML = h || '<div class="wbs-empty">没有找到「' + esc(d.q) + "」" + (st.type ? "，可以点「全部」看看别的类型" : "") + "</div>";
    setActive(n ? 0 : -1);
  }

  function setActive(i, noScroll) {
    var old = el.list.querySelector(".wbs-it.on");
    if (old) { old.classList.remove("on"); old.removeAttribute("aria-selected"); }
    st.active = i;
    var cur = i >= 0 ? $("wbs-o-" + i) : null;
    if (cur) {
      cur.classList.add("on");
      cur.setAttribute("aria-selected", "true");
      el.input.setAttribute("aria-activedescendant", cur.id);
      if (!noScroll && cur.scrollIntoView) { try { cur.scrollIntoView({ block: "nearest" }); } catch (e) { cur.scrollIntoView(false); } }
    } else {
      el.input.removeAttribute("aria-activedescendant");
    }
  }

  // ------------------------------------------------------------ 请求
  function schedule() {
    clearTimeout(st.timer);
    st.timer = setTimeout(function () { run(false); }, DEBOUNCE);
  }

  function run(force) {
    clearTimeout(st.timer);
    var q = el.input.value.replace(/\s+/g, " ").trim();
    if (!force && q === st.q && st.lastType === st.type) { return; }
    st.q = q;
    st.lastType = st.type;
    if (st.req) { try { st.req.abort(); } catch (e) {} st.req = null; }
    var seq = ++st.seq;
    if (!q) { st.counts = {}; renderChips(); setStatus(""); renderRecent(); return; }
    setStatus("搜索中…");
    var x = new XMLHttpRequest();
    x.open("GET", "/api/search?q=" + encodeURIComponent(q) + (st.type ? "&types=" + encodeURIComponent(st.type) : "") + "&limit=" + (st.type ? LIMIT_ONE : LIMIT_ALL));
    x.setRequestHeader("X-WB", "1");
    x.onload = function () {
      if (seq !== st.seq) { return; }
      st.req = null;
      var d = null;
      try { d = JSON.parse(x.responseText); } catch (e) {}
      if (x.status === 401) { setStatus("登录已过期，请刷新页面重新登录", true); return; }
      if (!d || !d.ok) { setStatus((d && d.msg) || ("搜索失败（" + x.status + "）"), true); return; }
      st.types = d.types || [];
      if (!st.type) {
        st.counts = {};
        for (var i = 0; i < d.groups.length; i++) { if (d.groups[i].items.length) { st.counts[d.groups[i].type] = d.groups[i].items.length + (d.groups[i].more ? "+" : ""); } }
      }
      renderChips();
      renderResults(d);
      var bad = d.groups.filter(function (g) { return !g.ok; }).map(function (g) { return g.label; });
      var total = st.rows.length;
      setStatus((d.partial ? "部分结果超时，先显示已找到的 · " : "") + (bad.length ? bad.join("、") + "出错，已跳过 · " : "") + (total ? "共 " + total + " 条" : ""), !!(d.partial || bad.length));
    };
    x.onerror = function () { if (seq === st.seq) { setStatus("网络不通，稍后再试", true); } };
    st.req = x;
    x.send(null);
  }

  // ------------------------------------------------------------ 选择与跳转
  function onKey(e) {
    var n = st.rows.length;
    if (e.key === "ArrowDown" || e.key === "Down") { e.preventDefault(); if (n) { setActive((st.active + 1) % n); } }
    else if (e.key === "ArrowUp" || e.key === "Up") { e.preventDefault(); if (n) { setActive((st.active - 1 + n) % n); } }
    else if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      if (st.timer && el.input.value.replace(/\s+/g, " ").trim() !== st.q) { run(false); return; }
      if (st.active >= 0) { choose(st.active); }
    }
  }

  function onListClick(e) {
    var clr = e.target.closest && e.target.closest("[data-clear]");
    if (clr) { try { localStorage.removeItem(LS); } catch (x) {} renderRecent(); el.input.focus(); return; }
    var more = e.target.closest && e.target.closest("[data-more]");
    if (more) { e.preventDefault(); st.type = more.getAttribute("data-more"); renderChips(); run(true); el.input.focus(); return; }
    var row = e.target.closest && e.target.closest("[data-i]");
    if (!row) { return; }
    var i = +row.getAttribute("data-i"), r = st.rows[i];
    if (!r) { return; }
    if (r.recent) { e.preventDefault(); choose(i); return; }
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) { return; }   // 新标签页打开：交给浏览器
    remember(st.q);
    close(true);   // 不 preventDefault：同源链接由工作台外壳（播放器宿主）接管，整页在 iframe 里切换
  }

  function choose(i) {
    var r = st.rows[i];
    if (!r) { return; }
    if (r.recent) { el.input.value = r.recent; run(true); return; }
    var a = $("wbs-o-" + i);
    if (a && a.tagName === "A") { a.click(); }
  }

  // ------------------------------------------------------------ 开关
  function open(opts) {
    opts = opts || {};
    build();
    if (st.open) { el.input.focus(); el.input.select(); return; }
    st.open = true;
    st.from = opts.from || null;
    st.back = document.activeElement;
    el.mask.setAttribute("aria-hidden", "false");
    if (typeof opts.q === "string") { el.input.value = opts.q; }
    renderChips();
    if (window.WBPop) { WBPop.open(el.mask, el.box, st.from); } else { el.mask.classList.add("open"); }
    st.q = null;
    run(true);
    setTimeout(function () { el.input.focus(); el.input.select(); }, 0);
  }

  function close(navigating) {
    if (!st.open) { return; }
    st.open = false;
    clearTimeout(st.timer);
    if (st.req) { try { st.req.abort(); } catch (e) {} st.req = null; }
    el.mask.setAttribute("aria-hidden", "true");
    if (window.WBPop) { WBPop.close(el.mask, el.box, st.from); } else { el.mask.classList.remove("open"); }
    var b = st.back;
    st.back = null;
    if (!navigating && b && b.focus && document.contains(b)) { try { b.focus({ preventScroll: true }); } catch (e) {} }
  }

  function isK(e) { return (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && (e.key === "k" || e.key === "K" || e.keyCode === 75); }

  function onGlobalKey(e) {
    if (!isK(e)) { return; }
    // 播放器宿主切页时，旧 iframe 可能短暂保留键盘焦点；始终操作当前活动页的面板。
    try {
      var host = window.top;
      if (host && host !== window && host.__wbHost === 1 && typeof host.__wbHostToggleSearch === "function" && host.__wbHostToggleSearch()) {
        e.preventDefault();
        e.stopPropagation();
        return;
      }
    } catch (x) {}
    e.preventDefault();
    e.stopPropagation();
    if (st.open) { close(); } else { open(); }
  }

  // 同源子 iframe：给它的 document 挂同一个键盘监听（跨源访问会抛错，忽略）
  function hook(win) {
    try {
      var d = win && win !== window ? win.document : null;
      // 标在 document 上：iframe 一开始的 about:blank 和导航后的页面共用同一个 window 对象
      if (!d || d.__wbsHooked || String(win.location.href) === "about:blank") { return; }
      d.__wbsHooked = true;
      d.addEventListener("keydown", onGlobalKey, true);
      var frames = win.document.getElementsByTagName("iframe");
      for (var i = 0; i < frames.length; i++) { hookFrame(frames[i]); }
    } catch (e) {}
  }
  function hookFrame(f) {
    try { if (f.contentWindow && f.contentDocument) { hook(f.contentWindow); } } catch (e) {}
    if (!f.__wbsLoad) { f.__wbsLoad = true; f.addEventListener("load", function () { try { hook(f.contentWindow); } catch (e) {} }); }
  }

  document.addEventListener("keydown", onGlobalKey, true);
  document.addEventListener("load", function (e) { if (e.target && e.target.tagName === "IFRAME") { hookFrame(e.target); } }, true);

  var MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");
  function init() {
    css();   // 顶栏按钮的样式也在这里，页面一出来就要有
    var b = $("wbSearchBtn");
    if (b && MAC) { var k = b.querySelector("kbd"); if (k) { k.textContent = "⌘K"; } b.title = "全局搜索（⌘K）"; }
    if (b && !b.__wbs) { b.__wbs = true; b.addEventListener("click", function (e) { e.preventDefault(); open({ from: b }); }); }
    var frames = document.getElementsByTagName("iframe");
    for (var i = 0; i < frames.length; i++) { hookFrame(frames[i]); }
  }
  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", init); } else { init(); }

  window.WBSearch = { open: open, close: function () { close(); }, toggle: function () { if (st.open) { close(); } else { open(); } },
    isOpen: function () { return st.open; }, hook: hook, _hl: hl };
})();
