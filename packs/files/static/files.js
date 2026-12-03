/* 文件快传页面（ES5）：分块上传（进度、失败续传/重试）、列表（缩略图/搜索/筛选/多选删除）、预览、永久保存、交给 Agent。
 * 剪贴板分段在 files-clip.js：分段切到「剪贴板」时（#fqApp data-tab="clip"），这里的粘贴 / 拖放上传让给它；
 * 弹窗和确认框通过 window.FQ 共用。 */
(function () {
  var app = document.getElementById("fqApp");
  if (!app || app.getAttribute("data-ready")) { return; }
  app.setAttribute("data-ready", "1");

  var S = { items: [], settings: null, kind: "", q: "", sel: {}, queue: [], running: 0, focus: app.getAttribute("data-focus") || "", now: 0 };
  var MAX_PAR = 2;
  var ICO = {
    eye: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>',
    dl: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg>',
    ag: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 14h.01M15 14h.01"/></svg>',
    pin: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/></svg>',
    del: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
    file: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/></svg>'
  };

  function $(id) { return document.getElementById(id); }
  var esc = WBC.esc, two = WBC.two;   // 公共库 static/wb-common.js（外壳 head 加载）
  function human(n) {
    n = +n || 0;
    if (n < 1024) { return n + " B"; }
    var u = ["KB", "MB", "GB", "TB"], i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
    return n.toFixed(n < 10 ? 1 : 0) + " " + u[i];
  }
  function ftime(t) { var d = new Date(t * 1000); return two(d.getMonth() + 1) + "-" + two(d.getDate()) + " " + WBC.hm(d); }
  function toast(t, err) { WBC.toast(t, { id: "fqToast", cls: "fq-toast", ms: 2800, err: err }); }
  function api(method, url, body, cb) { return WBC.xhr(method, url, body, cb); }
  function clipTab() { return app.getAttribute("data-tab") === "clip"; }

  /* ---------- 弹窗（3D，没有 WBPop 时直接显隐） ---------- */
  function openDlg(maskId, from) {
    var m = $(maskId), b = m.firstElementChild;
    m._from = from || null; m._back = document.activeElement;
    m.setAttribute("aria-hidden", "false");
    if (window.WBPop) { window.WBPop.open(m, b, from); } else { m.classList.add("open"); }
  }
  function closeDlg(maskId) {
    var m = $(maskId);
    if (!m.classList.contains("open")) { return; }
    m.setAttribute("aria-hidden", "true");
    if (m.id === "fqPvMask") { var v = $("fqPvBody").querySelector("video,audio"); if (v) { try { v.pause(); } catch (e) {} } }
    var done = function () { if (m.id === "fqPvMask") { $("fqPvBody").innerHTML = ""; } };
    if (window.WBPop) { window.WBPop.close(m, m.firstElementChild, m._from); setTimeout(done, 450); } else { m.classList.remove("open"); done(); }
    try { if (m._back && m._back.focus) { m._back.focus(); } } catch (e) {}
  }
  ["fqPvMask", "fqCfMask", "fqStMask"].forEach(function (id) {
    var m = $(id);
    m.addEventListener("click", function (e) {
      if (e.target === m || (e.target.closest && e.target.closest("[data-close]"))) { closeDlg(id); }
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" && e.keyCode !== 27) { return; }
    ["fqCfMask", "fqStMask", "fqPvMask"].some(function (id) { if ($(id).classList.contains("open")) { closeDlg(id); return true; } return false; });
  });

  /* ---------- 上传 ---------- */
  function pasteName(type) {
    var d = new Date(), ext = (type || "image/png").split("/")[1] || "png";
    if (ext === "jpeg") { ext = "jpg"; }
    return "截图-" + d.getFullYear() + two(d.getMonth() + 1) + two(d.getDate()) + "-" + two(d.getHours()) + two(d.getMinutes()) + two(d.getSeconds()) + "." + ext.replace(/[^a-z0-9]/g, "");
  }
  function addFiles(list, fromPaste) {
    var n = 0;
    for (var i = 0; i < list.length; i++) {
      var f = list[i];
      if (!f) { continue; }
      var name = f.name || "";
      if (fromPaste && (!name || /^image\.(png|jpe?g|gif|webp)$/i.test(name))) { name = pasteName(f.type); }
      S.queue.push({ key: Math.random().toString(36).slice(2), file: f, name: name || "未命名", size: f.size, state: "wait", uid: "", sent: 0, msg: "等待上传" });
      n++;
    }
    if (n) { renderQueue(); pump(); }
  }
  function pump() {
    while (S.running < MAX_PAR) {
      var it = null;
      for (var i = 0; i < S.queue.length; i++) { if (S.queue[i].state === "wait") { it = S.queue[i]; break; } }
      if (!it) { break; }
      start(it);
    }
  }
  function fail(it, msg, retry) {
    it.state = "err"; it.msg = msg; it.retry = retry !== false; S.running--; it.xhr = null; renderQueue(); pump();
  }
  function start(it) {
    var st = S.settings;
    it.state = "up"; S.running++; it.msg = "准备上传…";
    if (!it.size) { fail(it, "文件是空的（0 字节），没有上传", false); return; }
    if (st && it.size > st.max_mb * 1048576) { fail(it, "太大了（" + human(it.size) + "），单个上限 " + st.max_mb + " MB", false); return; }
    renderQueue();
    var go = function () { chunk(it); };
    if (it.uid) {
      api("GET", "/api/files/upload/status?uid=" + it.uid, null, function (r) {
        if (r.ok && r.done) { finish(it, r.item); return; }
        if (r.ok) { it.sent = r.received || 0; go(); return; }
        it.uid = ""; it.sent = 0; start2(it);
      });
    } else { start2(it); }
  }
  function start2(it) {
    api("POST", "/api/files/upload/init", { name: it.name, size: it.size }, function (r) {
      if (!r.ok) { fail(it, r.msg || "开始上传失败", !/太大|空的/.test(r.msg || "")); return; }
      it.uid = r.uid; it.sent = 0; it.chunk = r.chunk || 8388608; chunk(it);
    });
  }
  function chunk(it) {
    if (it.state !== "up") { return; }
    var size = it.chunk || (S.settings && S.settings.chunk) || 8388608;
    var end = Math.min(it.size, it.sent + size);
    var blob = it.file.slice(it.sent, end);
    var x = new XMLHttpRequest();
    it.xhr = x;
    x.open("POST", "/api/files/upload/chunk?uid=" + it.uid + "&offset=" + it.sent);
    x.setRequestHeader("X-WB", "1");
    x.setRequestHeader("Content-Type", "application/octet-stream");
    x.upload.onprogress = function (e) { if (e.lengthComputable) { it.cur = e.loaded; drawBar(it); } };
    x.onload = function () {
      it.xhr = null; it.cur = 0;
      var r = null; try { r = JSON.parse(x.responseText); } catch (e) {}
      if (it.state !== "up") { return; }
      if (x.status === 409 && r && typeof r.received === "number") { it.sent = r.received; chunk(it); return; }
      if (!r || !r.ok) { fail(it, (r && r.msg) || ("上传失败（" + x.status + "）"), x.status !== 413); return; }
      if (r.done) { finish(it, r.item); return; }
      it.sent = r.received; drawBar(it); chunk(it);
    };
    x.onerror = function () { it.xhr = null; if (it.state === "up") { fail(it, "网络中断，可以点重试接着传"); } };
    x.send(blob);
  }
  function finish(it, item) {
    it.state = "done"; it.sent = it.size; it.msg = "已上传" + (item && item.name !== it.name ? "（重名，改为「" + item.name + "」）" : "");
    S.running--; it.item = item; renderQueue(); pump();
    if (item) { S.focus = item.id; }
    clearTimeout(S._reload); S._reload = setTimeout(load, 250);
    setTimeout(function () {
      if (it.state === "done") { S.queue = S.queue.filter(function (x) { return x !== it; }); renderQueue(); }
    }, 6000);
  }
  function drawBar(it) {
    var el = document.querySelector('[data-q="' + it.key + '"]');
    if (!el) { return; }
    var done = Math.min(it.size, it.sent + (it.cur || 0));
    var pct = it.size ? Math.floor(done * 100 / it.size) : 0;
    el.querySelector(".fq-bar i").style.width = pct + "%";
    el.querySelector(".fq-q-msg").textContent = it.state === "up" ? ("上传中 " + pct + "% · " + human(done) + " / " + human(it.size)) : it.msg;
  }
  function renderQueue() {
    var box = $("fqQueue");
    if (!S.queue.length) { box.hidden = true; box.innerHTML = ""; return; }
    box.hidden = false;
    var h = "";
    S.queue.forEach(function (it) {
      var pct = it.size ? Math.floor(Math.min(it.size, it.sent) * 100 / it.size) : 0;
      if (it.state === "done") { pct = 100; }
      h += '<div class="fq-q fq-q-' + it.state + '" data-q="' + esc(it.key) + '"><div class="fq-q-t"><b>' + esc(it.name) + '</b><span>' + human(it.size) + '</span></div>' +
        '<div class="fq-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '"><i style="width:' + pct + '%"></i></div>' +
        '<div class="fq-q-f"><span class="fq-q-msg">' + esc(it.state === "up" ? "上传中 " + pct + "%" : it.msg) + '</span>' +
        (it.state === "err" && it.retry ? '<button type="button" class="fq-btn sm" data-qact="retry">重试</button>' : "") +
        (it.state === "up" || it.state === "wait" ? '<button type="button" class="fq-btn sm" data-qact="cancel">取消</button>' : "") +
        (it.state === "err" || it.state === "done" ? '<button type="button" class="fq-btn sm" data-qact="drop">移除</button>' : "") +
        "</div></div>";
    });
    box.innerHTML = h;
  }
  $("fqQueue").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-qact]") : null;
    if (!b) { return; }
    var key = b.closest("[data-q]").getAttribute("data-q"), it = null;
    S.queue.forEach(function (x) { if (x.key === key) { it = x; } });
    if (!it) { return; }
    var act = b.getAttribute("data-qact");
    if (act === "retry") { it.state = "wait"; it.msg = "等待上传"; renderQueue(); pump(); return; }
    if (act === "cancel") {
      var was = it.state;
      it.state = "err"; it.msg = "已取消"; it.retry = true;
      if (it.xhr) { try { it.xhr.abort(); } catch (e2) {} it.xhr = null; }
      if (was === "up") { S.running--; }
      if (it.uid) { api("POST", "/api/files/upload/cancel", { uid: it.uid }, function () {}); it.uid = ""; it.sent = 0; }
      renderQueue(); pump(); return;
    }
    S.queue = S.queue.filter(function (x) { return x !== it; });
    if (it.uid && it.state === "err") { api("POST", "/api/files/upload/cancel", { uid: it.uid }, function () {}); }
    renderQueue();
  });

  var input = $("fqInput"), cam = $("fqCamInput"), drop = $("fqDrop");
  $("fqPick").addEventListener("click", function (e) { e.stopPropagation(); input.click(); });
  $("fqCam").addEventListener("click", function (e) { e.stopPropagation(); cam.click(); });
  input.addEventListener("change", function () { addFiles(input.files); input.value = ""; });
  cam.addEventListener("change", function () { addFiles(cam.files, true); cam.value = ""; });
  drop.addEventListener("click", function (e) { if (e.target === drop || (e.target.closest && !e.target.closest("button"))) { input.click(); } });
  drop.addEventListener("keydown", function (e) { if (e.target === drop && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); input.click(); } });
  var dragN = 0;
  function hasFiles(e) { var t = e.dataTransfer && e.dataTransfer.types; if (!t) { return false; } for (var i = 0; i < t.length; i++) { if (t[i] === "Files") { return true; } } return false; }
  document.addEventListener("dragenter", function (e) { if (!hasFiles(e) || clipTab()) { return; } dragN++; drop.classList.add("over"); });
  document.addEventListener("dragleave", function () { dragN = Math.max(0, dragN - 1); if (!dragN) { drop.classList.remove("over"); } });
  document.addEventListener("dragover", function (e) { if (hasFiles(e) && !clipTab()) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  document.addEventListener("drop", function (e) {
    if (!hasFiles(e) || clipTab()) { return; }
    e.preventDefault(); dragN = 0; drop.classList.remove("over");
    addFiles(e.dataTransfer.files);
  });
  document.addEventListener("paste", function (e) {
    var t = e.target;
    if (clipTab()) { return; }
    if (t && (t.tagName === "TEXTAREA" || (t.tagName === "INPUT" && t.type !== "checkbox"))) { return; }
    var cd = e.clipboardData, out = [];
    if (!cd) { return; }
    if (cd.files && cd.files.length) { for (var i = 0; i < cd.files.length; i++) { out.push(cd.files[i]); } }
    else if (cd.items) { for (var j = 0; j < cd.items.length; j++) { if (cd.items[j].kind === "file") { var f = cd.items[j].getAsFile(); if (f) { out.push(f); } } } }
    if (out.length) { e.preventDefault(); addFiles(out, true); toast("已加入上传：" + out.length + " 个"); }
  });

  /* ---------- 列表 ---------- */
  function load() {
    var url = "/api/files/list?q=" + encodeURIComponent(S.q) + "&kind=" + encodeURIComponent(S.kind);
    api("GET", url, null, function (r, code) {
      if (!r.ok) { $("fqList").innerHTML = '<div class="fq-empty wb-sub-pill err">列表读不出来（' + esc(r.msg || code) + '）<button type="button" class="fq-btn sm" id="fqRetryList">重试</button></div>'; return; }
      S.items = r.items || []; S.settings = r.settings || S.settings; S.now = r.now || Math.floor(Date.now() / 1000);
      var ids = {};
      S.items.forEach(function (g) { ids[g.group] = 1; });
      Object.keys(S.sel).forEach(function (k) { if (!ids[k]) { delete S.sel[k]; } });
      render();
    });
  }
  $("fqList").addEventListener("click", function (e) { if (e.target.id === "fqRetryList") { load(); } });
  function leftText(f) {
    if (f.pinned) { return '<span class="fq-tag pin">永久保存</span>'; }
    if (f.days_left === 0) { return '<span class="fq-tag warn">今天到期</span>'; }
    return '<span class="fq-tag' + (f.days_left <= 1 ? " warn" : "") + '">剩 ' + f.days_left + " 天</span>";
  }
  function thumb(f) {
    var e = esc((f.ext || "?").slice(0, 4).toUpperCase());
    if (f.thumb) { return '<img loading="lazy" decoding="async" alt="" src="/api/files/thumb?id=' + f.id + '" data-ext="' + e + '">'; }
    return '<span class="fq-ext k-' + esc(f.kind) + '">' + e + "</span>";
  }
  function acts(f, canAsk) {
    return '<div class="fq-acts">' +
      '<button type="button" class="fq-ib" data-act="preview" title="预览" aria-label="预览 ' + esc(f.name) + '">' + ICO.eye + "<span>预览</span></button>" +
      '<a class="fq-ib" data-act="dl" href="/api/files/raw?id=' + f.id + '&amp;dl=1" download title="下载" aria-label="下载 ' + esc(f.name) + '">' + ICO.dl + "<span>下载</span></a>" +
      (canAsk ? '<button type="button" class="fq-ib ag" data-act="ask" title="交给 Agent">' + ICO.ag + "<span>交给 Agent</span></button>" : "") +
      '<button type="button" class="fq-ib' + (f.pinned ? " on" : "") + '" data-act="pin" aria-pressed="' + (f.pinned ? "true" : "false") + '" title="' + (f.pinned ? "取消永久保存" : "永久保存（不会到期删除）") + '">' + ICO.pin + "<span>" + (f.pinned ? "已永久" : "永久") + "</span></button>" +
      '<button type="button" class="fq-ib del" data-act="del" title="删除" aria-label="删除 ' + esc(f.name) + '">' + ICO.del + "<span>删除</span></button></div>";
  }
  function render() {
    var list = $("fqList"), st = S.settings || {};
    if (!clipTab()) { $("fqSub").textContent = "保留 " + (st.keep_days || 7) + " 天 · 单个 ≤ " + (st.max_mb || 200) + " MB" + (st.disk_free != null ? " · 服务器剩余 " + human(st.disk_free) : ""); }
    $("fqFoot").textContent = st.usage ? ("共 " + st.usage.files + " 个文件，占用 " + human(st.usage.bytes)) : "";
    if (!S.items.length) {
      list.innerHTML = '<div class="fq-empty wb-sub-pill">' + (S.q || S.kind ? "没有符合条件的文件" : "还没有文件。拖进来、点「选择文件」，或在电脑上直接粘贴截图。") + "</div>";
      updSel(); return;
    }
    var h = "";
    S.items.forEach(function (g) {
      var checked = S.sel[g.group] ? " checked" : "";
      h += '<article class="fq-item' + (S.sel[g.group] ? " sel" : "") + '" data-group="' + esc(g.group) + '">' +
        '<div class="fq-row" data-id="' + g.id + '">' +
        '<label class="fq-ck" title="选择"><input type="checkbox" data-sel="' + esc(g.group) + '"' + checked + ' aria-label="选择 ' + esc(g.name) + '"></label>' +
        '<button type="button" class="fq-thumb" data-act="preview" tabindex="-1" aria-hidden="true">' + thumb(g) + "</button>" +
        '<div class="fq-info"><button type="button" class="fq-name" data-act="preview" title="' + esc(g.name) + '">' + esc(g.name) + "</button>" +
        '<div class="fq-meta">' + (g.v > 1 ? '<span class="fq-tag">v' + g.v + (g.by_name ? " · " + esc(g.by_name) : "") + "</span>" : "") +
        "<span>" + human(g.size) + "</span><span>" + ftime(g.created) + "</span>" + leftText(g) + "</div></div>" + acts(g, true) + "</div>";
      if (g.versions && g.versions.length) {
        h += '<div class="fq-vers" aria-label="版本">';
        g.versions.forEach(function (v) {
          h += '<div class="fq-row fq-ver" data-id="' + v.id + '"><span class="fq-vline" aria-hidden="true"></span>' +
            '<div class="fq-info"><div class="fq-vtag">v' + v.v + (v.by_name ? " · " + esc(v.by_name) : "") + (v.note ? " · " + esc(v.note) : "") + "</div>" +
            '<button type="button" class="fq-name" data-act="preview" title="' + esc(v.name) + '">' + esc(v.name) + "</button>" +
            '<div class="fq-meta"><span>' + human(v.size) + "</span><span>" + ftime(v.created) + "</span>" + leftText(v) + "</div></div>" + acts(v, true) + "</div>";
        });
        h += "</div>";
      }
      h += "</article>";
    });
    list.innerHTML = h;
    updSel();
    if (S.focus) {
      var row = list.querySelector('[data-id="' + S.focus + '"]');
      S.focus = "";
      if (row) {
        row.classList.add("flash");
        try { row.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (e) { row.scrollIntoView(); }
        setTimeout(function () { row.classList.remove("flash"); }, 2400);
      }
    }
  }
  $("fqList").addEventListener("error", function (e) {
    var t = e.target;
    if (t && t.tagName === "IMG" && t.parentNode) { var s = document.createElement("span"); s.className = "fq-ext k-image"; s.textContent = t.getAttribute("data-ext") || "IMG"; t.parentNode.replaceChild(s, t); }
  }, true);
  function findFile(id) {
    var hit = null;
    S.items.forEach(function (g) { if (g.id === id) { hit = g; } (g.versions || []).forEach(function (v) { if (v.id === id) { hit = v; } }); });
    return hit;
  }
  function groupOf(gid) { var hit = null; S.items.forEach(function (g) { if (g.group === gid) { hit = g; } }); return hit; }
  $("fqList").addEventListener("change", function (e) {
    var t = e.target;
    if (!t.getAttribute || !t.getAttribute("data-sel")) { return; }
    var gid = t.getAttribute("data-sel");
    if (t.checked) { S.sel[gid] = 1; } else { delete S.sel[gid]; }
    var art = t.closest(".fq-item"); if (art) { art.classList.toggle("sel", t.checked); }
    updSel();
  });
  function selGroups() { return S.items.filter(function (g) { return S.sel[g.group]; }); }
  function updSel() {
    var gs = selGroups(), n = 0;
    gs.forEach(function (g) { n += 1 + (g.versions ? g.versions.length : 0); });
    $("fqSelN").textContent = gs.length ? ("已选 " + gs.length + " 组 · " + n + " 个文件") : "未选择";
    $("fqDelSel").disabled = !gs.length; $("fqAskSel").disabled = !gs.length;
    var all = $("fqAll");
    all.checked = !!S.items.length && gs.length === S.items.length;
    all.indeterminate = !!gs.length && gs.length < S.items.length;
  }
  $("fqAll").addEventListener("change", function () {
    var on = this.checked; S.sel = {};
    if (on) { S.items.forEach(function (g) { S.sel[g.group] = 1; }); }
    render();
  });
  $("fqList").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-act]") : null;
    if (!b) { return; }
    var row = b.closest("[data-id]"), f = row && findFile(row.getAttribute("data-id"));
    if (!f) { return; }
    var act = b.getAttribute("data-act");
    if (act === "dl") { return; }
    e.preventDefault();
    if (act === "preview") { preview(f, b); }
    else if (act === "ask") { ask([f], b); }
    else if (act === "pin") { pin(f, b); }
    else if (act === "del") { confirmDel([f.id], f, b); }
  });

  /* ---------- 搜索 / 筛选 ---------- */
  var tmr = null;
  $("fqSearch").addEventListener("input", function () { var v = this.value; clearTimeout(tmr); tmr = setTimeout(function () { S.q = v.replace(/^\s+|\s+$/g, ""); load(); }, 250); });
  $("fqChips").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-kind]") : null;
    if (!b) { return; }
    S.kind = b.getAttribute("data-kind");
    var cs = this.querySelectorAll("[data-kind]");
    for (var i = 0; i < cs.length; i++) { cs[i].classList.toggle("on", cs[i] === b); cs[i].setAttribute("aria-pressed", cs[i] === b ? "true" : "false"); }
    load();
  });

  /* ---------- 预览 ---------- */
  var cur = null;
  function preview(f, from) {
    cur = f;
    $("fqPvTitle").textContent = f.name;
    $("fqPvSub").textContent = human(f.size) + " · " + ftime(f.created) + (f.v > 1 ? " · v" + f.v + (f.by_name ? " · " + f.by_name : "") : "");
    $("fqPvDl").setAttribute("href", "/api/files/raw?id=" + f.id + "&dl=1");
    $("fqPvDl").setAttribute("download", f.name);
    var body = $("fqPvBody"), src = "/api/files/raw?id=" + f.id;
    if (f.kind === "image") { body.innerHTML = '<img class="fq-pv-img" alt="' + esc(f.name) + '" src="' + src + '">'; }
    else if (f.kind === "video") { body.innerHTML = '<video class="fq-pv-media" controls playsinline preload="metadata" src="' + src + '"></video>'; }
    else if (f.kind === "audio") { body.innerHTML = '<div class="fq-pv-audio">' + ICO.file + '<audio controls preload="metadata" src="' + src + '"></audio></div>'; }
    else if (f.kind === "pdf") { body.innerHTML = '<iframe class="fq-pv-pdf" title="' + esc(f.name) + '" src="' + src + '"></iframe><p class="fq-pv-note">显示不全？<a href="' + src + '" target="_blank" rel="noopener">在新窗口打开 PDF</a></p>'; }
    else if (f.kind === "text") {
      body.innerHTML = '<div class="fq-pv-load">正在读取…</div>';
      api("GET", "/api/files/text?id=" + f.id, null, function (r) {
        if (cur !== f) { return; }
        if (!r.ok) { body.innerHTML = '<div class="fq-pv-none">' + esc(r.msg || "读不出来") + "</div>"; return; }
        body.innerHTML = '<pre class="fq-pv-text"></pre><p class="fq-pv-note">编码 ' + esc(r.encoding) + (r.truncated ? " · 文件较长，只显示前 " + r.chars + " 字，完整内容请下载" : "") + "</p>";
        body.querySelector("pre").textContent = r.text;
      });
    } else {
      body.innerHTML = '<div class="fq-pv-none">' + ICO.file + "<p>「" + esc((f.ext || "").toUpperCase() || "这种") + "」文件不能在线预览，下载后用对应软件打开。</p></div>";
    }
    $("fqPvAsk").hidden = false;
    openDlg("fqPvMask", from);
  }
  $("fqPvAsk").addEventListener("click", function () { if (cur) { ask([cur], this); } });

  /* ---------- 永久保存 ---------- */
  function pin(f, b) {
    b.disabled = true;
    api("POST", "/api/files/pin", { id: f.id, pinned: !f.pinned }, function (r) {
      b.disabled = false;
      if (!r.ok) { toast(r.msg || "没改成", true); return; }
      toast(r.item.pinned ? "已设为永久保存" : "已取消永久保存，" + (r.item.days_left === 0 ? "今天到期" : r.item.days_left + " 天后到期"));
      load();
    });
  }

  /* ---------- 删除 ---------- */
  var pendingDel = null, pendingFn = null;
  function confirmAsk(title, html, okText, fn, from) {   // 通用确认（剪贴板「清空」也用）
    pendingDel = null; pendingFn = fn;
    $("fqCfTitle").textContent = title; $("fqCfOk").textContent = okText || "确定";
    $("fqCfBody").innerHTML = html;
    openDlg("fqCfMask", from);
  }
  function confirmDel(ids, f, from) {
    pendingDel = ids; pendingFn = null;
    $("fqCfTitle").textContent = "删除文件"; $("fqCfOk").textContent = "删除";
    var h;
    if (f) {
      var g = groupOf(f.group), more = g && g.id === f.id && g.versions && g.versions.length;
      h = "<p>删除「<b>" + esc(f.name) + "</b>」（" + human(f.size) + "）？</p><p>删除后立即释放空间，<b>不能恢复</b>。</p>" +
        (more ? "<p class=\"fq-cf-tip\">它下面还有 " + g.versions.length + " 个版本，会保留，最早的版本自动成为主文件。</p>" : "");
    } else {
      var n = 0, bytes = 0;
      selGroups().forEach(function (g) { [g].concat(g.versions || []).forEach(function (x) { n++; bytes += x.size; }); });
      h = "<p>删除选中的 <b>" + selGroups().length + "</b> 组共 <b>" + n + "</b> 个文件（含版本，" + human(bytes) + "）？</p><p>删除后立即释放空间，<b>不能恢复</b>。</p>";
    }
    $("fqCfBody").innerHTML = h;
    openDlg("fqCfMask", from);
  }
  $("fqCfOk").addEventListener("click", function () {
    var ids = pendingDel, btn = this;
    if (pendingFn) { var fn = pendingFn; pendingFn = null; closeDlg("fqCfMask"); fn(); return; }
    if (!ids || !ids.length) { closeDlg("fqCfMask"); return; }
    btn.disabled = true;
    api("POST", "/api/files/delete", { ids: ids }, function (r) {
      btn.disabled = false; pendingDel = null; closeDlg("fqCfMask");
      if (!r.ok) { toast(r.msg || "没删成", true); return; }
      toast("已删除 " + r.deleted + " 个，释放 " + human(r.freed));
      if ($("fqPvMask").classList.contains("open") && cur && ids.indexOf(cur.id) >= 0) { closeDlg("fqPvMask"); }
      load();
    });
  });
  $("fqDelSel").addEventListener("click", function () {
    var ids = [];
    selGroups().forEach(function (g) { ids.push(g.id); (g.versions || []).forEach(function (v) { ids.push(v.id); }); });
    if (ids.length) { confirmDel(ids, null, this); }
  });

  /* ---------- 交给 Agent（平台通用弹窗 WBHandoff） ---------- */
  function tplFor(fs) {
    var t = [], e = (fs[0] && fs[0].ext) || "";
    if (/^(csv|xlsx|xls)$/.test(e)) { t.push(["分析这个表", "请分析这个表：数据概况、主要趋势、异常值，最后给出结论和建议。"]); }
    if (/^(docx|doc|pdf|md|txt)$/.test(e)) {
      t.push(["改合同条款", "请把这份文件第 3 条改成：……\n改完存成新版本（files.save_version）发回给我，并说明改了哪些地方。"]);
      t.push(["提炼要点", "请提炼这份文件的要点、风险和需要我注意的条款。"]);
    }
    if (fs[0] && fs[0].kind === "image") { t.push(["识别文字", "请识别图片里的文字，整理成文本发我。"]); }
    t.push(["改完发回新版本", "请按下面的要求修改，改完用 files.save_version 存成新版本：\n"]);
    return t;
  }
  function summary(f) { return human(f.size) + " · " + (f.ext || "无扩展名").toUpperCase() + (f.v > 1 ? " · v" + f.v : ""); }
  function ask(fs, from) {
    if (!window.WBHandoff) { toast("交给 Agent 的弹窗还没加载好，稍等再点", true); return; }
    window.WBHandoff.open({
      plugin: "files", from: from, title: fs.length > 1 ? "把 " + fs.length + " 个文件交给 Agent" : "交给 Agent",
      objects: fs.map(function (f) { return { type: "file", id: f.id, name: f.name, summary: summary(f) }; }),
      templates: tplFor(fs),
      onDone: function (r) { toast("已发给 " + (r.agent_name || "Agent") + "，改好的新版本会挂在原件下面"); }
    });
  }
  $("fqAskSel").addEventListener("click", function () { var gs = selGroups(); if (gs.length) { ask(gs.slice(0, 20), this); } });

  /* ---------- 设置 ---------- */
  $("fqSetBtn").addEventListener("click", function () {
    var st = S.settings || {};
    $("fqStMax").value = st.max_mb || 200; $("fqStDays").value = st.keep_days || 7; $("fqStRes").value = st.reserve_mb != null ? st.reserve_mb : 1024;
    var cs = st.clip || {};
    $("fqStClipDays").value = cs.keep_days != null ? cs.keep_days : 7; $("fqStClipNotify").checked = cs.notify !== false;
    $("fqStMsg").textContent = "";
    $("fqStInfo").textContent = (st.disk_free != null ? "服务器磁盘剩余 " + human(st.disk_free) + "。" : "") + (st.usage ? "文件快传占用 " + human(st.usage.bytes) + "（" + st.usage.files + " 个文件）。" : "");
    openDlg("fqStMask", this);
  });
  $("fqStSave").addEventListener("click", function () {
    var mx = +$("fqStMax").value, dy = +$("fqStDays").value, rs = +$("fqStRes").value, btn = this, msg = $("fqStMsg");
    if (!(mx >= 1 && mx <= 4096) || Math.floor(mx) !== mx) { msg.textContent = "单个上限填 1–4096 的整数"; return; }
    if (!(dy >= 1 && dy <= 3650) || Math.floor(dy) !== dy) { msg.textContent = "保留天数填 1–3650 的整数"; return; }
    if (!(rs >= 0 && rs <= 1048576) || Math.floor(rs) !== rs) { msg.textContent = "保留余量填 0–1048576 的整数"; return; }
    var cd = +$("fqStClipDays").value, cn = $("fqStClipNotify").checked ? "1" : "0";
    if ($("fqStClipDays").value === "" || !(cd >= 0 && cd <= 365) || Math.floor(cd) !== cd) { msg.textContent = "剪贴板保留天数填 0–365 的整数"; return; }
    btn.disabled = true; msg.textContent = "正在保存…";
    api("POST", "/api/plugin-admin/settings", { id: "files", values: { files_max_mb: String(mx), files_keep_days: String(dy), files_reserve_mb: String(rs),
      files_clip_keep_days: String(cd), files_clip_notify: cn } }, function (r) {
      if (!r.ok) { btn.disabled = false; msg.textContent = r.msg || "没保存上"; return; }
      btn.disabled = false;
      closeDlg("fqStMask"); toast("设置已保存"); load();
      if (window.FQClip && window.FQClip.reload) { window.FQClip.reload(); }
    });
  });

  window.addEventListener("beforeunload", function (e) {
    var busy = S.queue.some(function (x) { return x.state === "up" || x.state === "wait"; });
    if (busy) { e.preventDefault(); e.returnValue = "还有文件在上传"; return e.returnValue; }
  });
  window.FQ = { openDlg: openDlg, closeDlg: closeDlg, confirm: confirmAsk, toast: toast, human: human, reloadFiles: load };
  /* 实时更新（2026-12-02）：别处（另一台设备上传 / 删除、Agent 写回新版本、到期清理）改了文件，安静重读列表；
     多选和筛选保留（load 本来就按现在的筛选取、只丢掉已经不在的选择），保住滚动位置 */
  WBC.onData(["file"], function () {
    var y = window.pageYOffset || 0;
    clearTimeout(S._reload); S._reload = setTimeout(function () { load(); setTimeout(function () { if ((window.pageYOffset || 0) !== y) { window.scrollTo(0, y); } }, 60); }, 50);
  });
  load();
})();
