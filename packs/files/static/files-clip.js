/* 文件快传 · 剪贴板分段（ES5）：文字和截图在手机 / 电脑之间互发。
 * 网页不能自动监听系统剪贴板：电脑上 Ctrl/⌘+V 粘贴到框里点「发送」，或点「粘贴并发送」（浏览器会问一次权限）；
 * 收到的一方点「复制」写回本机剪贴板。页面可见且在本分段时每 5 秒按 rev 检查一次，切回页面立即检查。
 * 接口：GET/POST /api/files/clip、GET /api/files/clip/img、POST /api/files/clip/pin|delete|clear（见 packs/files/clipweb.py）。
 * 共用 files.js 暴露的 window.FQ（弹窗、确认框）；公共库 WBC（static/wb-common.js）。 */
(function () {
  var app = document.getElementById("fqApp");
  if (!app || app.getAttribute("data-clip-ready")) { return; }
  app.setAttribute("data-clip-ready", "1");

  var POLL_MS = 5000;
  var TYPES = { "image/png": 1, "image/jpeg": 1, "image/webp": 1, "image/gif": 1 };
  var S = { items: [], rev: null, settings: null, skew: 0, timer: null, loading: false, again: false, open: {}, seen: null,
            mine: {}, pushEp: "", sending: 0, loaded: false };
  var ICO = {
    copy: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/></svg>',
    pin: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z"/></svg>',
    del: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>',
    dl: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg>'
  };

  function $(id) { return document.getElementById(id); }
  var esc = WBC.esc, two = WBC.two;
  function toast(t, err) { WBC.toast(t, { id: "fqToast", cls: "fq-toast", ms: 2800, err: err }); }
  function human(n) { return window.FQ && window.FQ.human ? window.FQ.human(n) : (Math.round(n / 1024) + " KB"); }
  function active() { return app.getAttribute("data-tab") === "clip"; }
  function trim(s) { return String(s || "").replace(/^\s+|\s+$/g, ""); }
  function nowSec() { return Math.floor(Date.now() / 1000) + S.skew; }
  function hint(t) { $("fqClipHint").textContent = t || ""; }

  /* ---------- 分段切换 ---------- */
  function urlFor(tab) {
    var parts = (location.search || "").replace(/^\?/, "").split("&"), out = [], i, k;
    for (i = 0; i < parts.length; i++) {
      if (!parts[i]) { continue; }
      k = parts[i].split("=")[0];
      if (k === "view" || (k === "id" && tab === "clip")) { continue; }
      out.push(parts[i]);
    }
    if (tab === "clip") { out.push("view=clip"); }
    return location.pathname + (out.length ? "?" + out.join("&") : "") + location.hash;
  }
  function setTab(tab) {
    if (tab !== "clip") { tab = "files"; }
    var was = app.getAttribute("data-tab");
    app.setAttribute("data-tab", tab);
    $("fqClipView").hidden = tab !== "clip";
    $("fqFilesView").hidden = tab === "clip";
    var as = $("fqTabs").querySelectorAll("a[data-tab]");
    for (var i = 0; i < as.length; i++) {
      var on = as[i].getAttribute("data-tab") === tab;
      as[i].classList.toggle("on", on);
      if (on) { as[i].setAttribute("aria-current", "page"); } else { as[i].removeAttribute("aria-current"); }
    }
    try { history.replaceState(history.state, "", urlFor(tab)); } catch (e) {}
    if (tab === "clip") {
      $("fqSub").textContent = "文字和截图在手机、电脑之间互发，点一下就能复制";
      load(); schedule();
    } else {
      stop();
      if (was === "clip" && window.FQ && window.FQ.reloadFiles) { window.FQ.reloadFiles(); }
    }
  }
  $("fqTabs").addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[data-tab]") : null;
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button > 0) { return; }
    e.preventDefault();
    setTab(a.getAttribute("data-tab"));
  });

  /* ---------- 轮询 ---------- */
  function stop() { clearTimeout(S.timer); S.timer = null; }
  function schedule() {
    stop();
    if (!active() || document.hidden) { return; }
    S.timer = setTimeout(function () { load(schedule); }, POLL_MS);
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { stop(); return; }
    if (active()) { load(); schedule(); }
  });

  function load(done) {
    if (S.loading) { S.again = true; if (done) { done(); } return; }
    S.loading = true;
    var url = "/api/files/clip" + (S.rev != null ? "?since=" + encodeURIComponent(S.rev) : "");
    WBC.api("GET", url).then(function (r) {
      S.loading = false;
      if (r.now) { S.skew = r.now - Math.floor(Date.now() / 1000); }
      S.settings = r.settings || S.settings;
      if (r.changed !== false) {
        var fresh = [];
        if (S.seen) {
          (r.items || []).forEach(function (it) { if (!S.seen[it.id] && !S.mine[it.id]) { fresh.push(it.id); } });
        }
        S.seen = {};
        (r.items || []).forEach(function (it) { S.seen[it.id] = 1; });
        S.items = r.items || []; S.rev = r.rev; S.loaded = true;
        render(fresh);
        if (fresh.length && active() && !document.hidden) { toast("收到 " + fresh.length + " 条新内容"); }
      } else {
        S.rev = r.rev;
        renderTimes();
      }
      if (S.again) { S.again = false; load(); }
      if (done) { done(); }
    }, function (e) {
      S.loading = false;
      if (!S.loaded) { $("fqClipList").innerHTML = '<div class="fq-empty wb-sub-pill err">剪贴板读不出来（' + esc(e.message) + '）<button type="button" class="fq-btn sm" data-act="retry">重试</button></div>'; }
      if (done) { done(); }
    });
  }

  /* ---------- 列表 ---------- */
  function rel(t) {
    var d = nowSec() - t;
    if (d < 45) { return "刚刚"; }
    if (d < 3600) { return Math.max(1, Math.round(d / 60)) + " 分钟前"; }
    var dt = new Date(t * 1000), today = new Date((nowSec()) * 1000);
    if (d < 6 * 3600 || dt.toDateString() === today.toDateString()) { return Math.floor(d / 3600) ? Math.floor(d / 3600) + " 小时前" : WBC.hm(dt); }
    var y = new Date(today.getTime() - 86400000);
    if (dt.toDateString() === y.toDateString()) { return "昨天 " + WBC.hm(dt); }
    return two(dt.getMonth() + 1) + "-" + two(dt.getDate()) + " " + WBC.hm(dt);
  }
  function card(it, i) {
    var cls = "fq-citem" + (i === 0 ? " latest" : "") + (it.pinned ? " pinned" : ""), body;
    if (it.kind === "image") {
      body = '<a class="fq-cimg" href="/api/files/clip/img?id=' + it.id + '" target="_blank" rel="noopener" title="查看原图（手机上可长按保存）">' +
        '<img alt="剪贴板图片" loading="lazy" decoding="async" src="/api/files/clip/img?id=' + it.id + '&amp;thumb=1"' +
        (it.w && it.h ? ' width="' + it.w + '" height="' + it.h + '"' : "") + "></a>";
    } else {
      body = '<div class="fq-ctxt' + (S.open[it.id] ? " open" : "") + '">' + esc(it.text) + "</div>" +
        '<button type="button" class="fq-cmore" data-act="more" hidden>' + (S.open[it.id] ? "收起" : "展开全文") + "</button>";
    }
    var meta = '<span class="fq-tag dev">' + esc(it.device || "未知设备") + "</span>" +
      '<span class="fq-ctime" data-t="' + it.created + '">' + rel(it.created) + "</span>" +
      (it.kind === "image" ? "<span>" + esc((it.ext || "").toUpperCase()) + " · " + human(it.size) + "</span>" : (it.chars > 200 ? "<span>" + it.chars + " 字</span>" : "")) +
      (i === 0 ? '<span class="fq-tag new">最新</span>' : "") + (it.pinned ? '<span class="fq-tag pin">置顶</span>' : "");
    var acts = '<button type="button" class="fq-btn pri fq-ccopy" data-act="copy">' + ICO.copy + "<span>复制</span></button>" +
      (it.kind === "image" ? '<a class="fq-ib" data-act="dl" href="/api/files/clip/img?id=' + it.id + '&amp;dl=1" download title="下载图片">' + ICO.dl + "<span>下载</span></a>" : "") +
      '<button type="button" class="fq-ib' + (it.pinned ? " on" : "") + '" data-act="pin" aria-pressed="' + (it.pinned ? "true" : "false") + '" title="' + (it.pinned ? "取消置顶" : "置顶（不会被挤掉、不过期）") + '">' + ICO.pin + "<span>" + (it.pinned ? "已置顶" : "置顶") + "</span></button>" +
      '<button type="button" class="fq-ib del" data-act="del" title="删除" aria-label="删除这条">' + ICO.del + "<span>删除</span></button>";
    return '<article class="' + cls + '" data-id="' + it.id + '"><div class="fq-cbody">' + body + '</div><div class="fq-cfoot"><div class="fq-cmeta">' + meta +
      '</div><div class="fq-cacts">' + acts + "</div></div></article>";
  }
  function render(fresh) {
    var list = $("fqClipList"), st = S.settings || {}, pinned = 0;
    S.items.forEach(function (it) { if (it.pinned) { pinned++; } });
    $("fqClipCount").textContent = S.items.length ? ("共 " + S.items.length + " 条" + (pinned ? "（置顶 " + pinned + "）" : "")) : "";
    $("fqClipClear").disabled = S.items.length === pinned;
    $("fqClipFoot").textContent = "最多保留 " + (st.max_items || 50) + " 条（置顶的不算）· " +
      (st.keep_days ? st.keep_days + " 天后自动删除" : "不自动过期") + " · " + (st.notify === false ? "新内容不推送" : "新内容会推送到其他已开启通知的设备");
    if (!S.items.length) {
      list.innerHTML = '<div class="fq-empty wb-sub-pill">剪贴板是空的。复制一段文字或截图，到这里粘贴后点「发送」，另一台设备打开这一页点「复制」就行。</div>';
      return;
    }
    var h = "";
    S.items.forEach(function (it, i) { h += card(it, i); });
    list.innerHTML = h;
    clampCheck();
    (fresh || []).forEach(function (id) {
      var el = list.querySelector('[data-id="' + id + '"]');
      if (el) { el.classList.add("flash"); setTimeout(function () { el.classList.remove("flash"); }, 2400); }
    });
  }
  function clampCheck() {
    var ts = $("fqClipList").querySelectorAll(".fq-ctxt");
    for (var i = 0; i < ts.length; i++) {
      var t = ts[i], more = t.nextElementSibling;
      if (!more) { continue; }
      more.hidden = !(t.classList.contains("open") || t.scrollHeight > t.clientHeight + 2);
    }
  }
  function renderTimes() {
    var ts = $("fqClipList").querySelectorAll(".fq-ctime");
    for (var i = 0; i < ts.length; i++) { ts[i].textContent = rel(+ts[i].getAttribute("data-t")); }
  }
  window.addEventListener("resize", function () { if (active()) { clampCheck(); } });
  function find(id) { var hit = null; S.items.forEach(function (it) { if (it.id === id) { hit = it; } }); return hit; }

  $("fqClipList").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-act]") : null;
    if (!b) { return; }
    var act = b.getAttribute("data-act");
    if (act === "retry") { load(); return; }
    var row = b.closest("[data-id]"), it = row && find(row.getAttribute("data-id"));
    if (!it || act === "dl") { return; }
    e.preventDefault();
    if (act === "more") {
      var t = row.querySelector(".fq-ctxt"), on = !t.classList.contains("open");
      t.classList.toggle("open", on); S.open[it.id] = on; b.textContent = on ? "收起" : "展开全文";
    } else if (act === "copy") { copy(it, b); }
    else if (act === "pin") { pin(it, b); }
    else if (act === "del") { del(it, b); }
  });

  /* ---------- 复制 ---------- */
  function copied(btn, ok, msg) {
    if (!ok) { toast(msg || "没复制成功", true); return; }
    var sp = btn.querySelector("span");
    btn.classList.add("done"); if (sp) { sp.textContent = "已复制"; }
    clearTimeout(btn._t);
    btn._t = setTimeout(function () { btn.classList.remove("done"); if (sp) { sp.textContent = "复制"; } }, 1600);
    toast(msg || "已复制到剪贴板");
  }
  function legacyCopy(text) {
    var ta = document.createElement("textarea"), ok = false, act = document.activeElement;
    ta.value = text; ta.setAttribute("readonly", ""); ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;";
    document.body.appendChild(ta);
    ta.select();
    try { ta.setSelectionRange(0, text.length); } catch (e) {}
    try { ok = document.execCommand("copy"); } catch (e2) { ok = false; }
    document.body.removeChild(ta);
    try { if (act && act.focus) { act.focus(); } } catch (e3) {}
    return ok;
  }
  function copyText(text, btn) {
    var cb = navigator.clipboard;
    if (cb && cb.writeText) {
      cb.writeText(text).then(function () { copied(btn, true); }, function () {
        var ok2 = legacyCopy(text);
        copied(btn, ok2, ok2 ? "" : "浏览器不让复制，请长按文字手动复制");
      });
      return;
    }
    var ok = legacyCopy(text);
    copied(btn, ok, ok ? "" : "浏览器不让复制，请长按文字手动复制");
  }
  function toPng(blob) {
    if (blob.type === "image/png") { return Promise.resolve(blob); }
    return new Promise(function (res, rej) {
      var img = new Image(), u = URL.createObjectURL(blob);
      img.onload = function () {
        try {
          var c = document.createElement("canvas");
          c.width = img.naturalWidth; c.height = img.naturalHeight;
          c.getContext("2d").drawImage(img, 0, 0);
          URL.revokeObjectURL(u);
          c.toBlob(function (b) { if (b) { res(b); } else { rej(new Error("转换失败")); } }, "image/png");
        } catch (e) { URL.revokeObjectURL(u); rej(e); }
      };
      img.onerror = function () { URL.revokeObjectURL(u); rej(new Error("图片打不开")); };
      img.src = u;
    });
  }
  function imgFallback(btn) {
    toast("这个浏览器不能直接复制图片：点「下载」保存，手机上可点开图片后长按保存", true);
    var row = btn.closest("[data-id]"), dl = row && row.querySelector('[data-act="dl"]');
    if (dl) { dl.classList.add("hl"); setTimeout(function () { dl.classList.remove("hl"); }, 2400); }
  }
  function copyImage(it, btn) {
    var cb = navigator.clipboard;
    if (!cb || !cb.write || typeof window.ClipboardItem !== "function") { imgFallback(btn); return; }
    var blobP = fetch("/api/files/clip/img?id=" + it.id, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) { throw new Error("图片取不到（" + r.status + "）"); }
      return r.blob();
    }).then(toPng);
    var p;
    try {   // Safari 要在点击的同一刻建 ClipboardItem（内容给 Promise）
      p = cb.write([new window.ClipboardItem({ "image/png": blobP })]);
    } catch (e) {
      p = blobP.then(function (b) { return cb.write([new window.ClipboardItem({ "image/png": b })]); });
    }
    p.then(function () { copied(btn, true, "图片已复制到剪贴板"); }, function () {
      blobP.then(function (b) { return cb.write([new window.ClipboardItem({ "image/png": b })]); })
        .then(function () { copied(btn, true, "图片已复制到剪贴板"); }, function () { imgFallback(btn); });
    });
  }
  function copy(it, btn) { if (it.kind === "image") { copyImage(it, btn); } else { copyText(it.text, btn); } }

  /* ---------- 置顶 / 删除 / 清空 ---------- */
  function pin(it, b) {
    b.disabled = true;
    WBC.post("/api/files/clip/pin", { id: it.id, pinned: !it.pinned }).then(function (r) {
      b.disabled = false;
      toast(r.item.pinned ? "已置顶：不会被挤掉、不会过期" : "已取消置顶");
      load();
    }, function (e) { b.disabled = false; toast(e.message || "没改成", true); if (e.status === 404) { load(); } });
  }
  function del(it, b) {
    b.disabled = true;
    WBC.post("/api/files/clip/delete", { id: it.id }).then(function () {
      S.items = S.items.filter(function (x) { return x.id !== it.id; });
      render(); toast("已删除"); load();
    }, function (e) { b.disabled = false; toast(e.message || "没删成", true); if (e.status === 404) { load(); } });
  }
  $("fqClipClear").addEventListener("click", function () {
    var n = 0;
    S.items.forEach(function (it) { if (!it.pinned) { n++; } });
    if (!n) { return; }
    var go = function () {
      WBC.post("/api/files/clip/clear", {}).then(function (r) { toast("已清空 " + r.deleted + " 条"); load(); },
        function (e) { toast(e.message || "没清空", true); });
    };
    if (window.FQ && window.FQ.confirm) {
      window.FQ.confirm("清空剪贴板", "<p>删除全部未置顶的 <b>" + n + "</b> 条？置顶的保留。</p><p>删除后<b>不能恢复</b>。</p>", "清空", go, this);
    } else { go(); }
  });

  /* ---------- 发送 ---------- */
  function pushEp() {
    try {
      if (!navigator.serviceWorker || !navigator.serviceWorker.getRegistration) { return; }
      navigator.serviceWorker.getRegistration().then(function (reg) {
        return reg && reg.pushManager ? reg.pushManager.getSubscription() : null;
      }).then(function (sub) { S.pushEp = (sub && sub.endpoint) || ""; }, function () {});
    } catch (e) {}
  }
  function busy(d) {
    S.sending = Math.max(0, S.sending + d);
    $("fqClipSend").disabled = S.sending > 0; $("fqClipPaste").disabled = S.sending > 0;
    hint(S.sending ? "正在发送…" : "");
  }
  function post(body, ctype, cb) {
    var x = new XMLHttpRequest();
    x.open("POST", "/api/files/clip");
    x.setRequestHeader("X-WB", "1");
    x.setRequestHeader("Content-Type", ctype);
    if (S.pushEp) { x.setRequestHeader("X-WB-Push", S.pushEp); }
    x.onload = function () { var r = null; try { r = JSON.parse(x.responseText); } catch (e) {} cb(r || { ok: false, msg: "服务器返回 " + x.status }); };
    x.onerror = function () { cb({ ok: false, msg: "网络不通" }); };
    x.send(body);
  }
  function sent(r, after) {
    busy(-1);
    if (!r.ok) { toast(r.msg || "没发出去", true); return; }
    S.mine[r.item.id] = 1;
    if (after) { after(); }
    toast(r.item.kind === "image" ? "图片已发送" : "已发送");
    load();
  }
  function sendText(text, clearBox) {
    var st = S.settings || {};
    if (!trim(text)) { toast("先粘贴或输入要发送的内容", true); $("fqClipText").focus(); return; }
    var bytes = 0;
    try { bytes = unescape(encodeURIComponent(text)).length; } catch (e) { bytes = text.length * 3; }
    if (bytes > (st.text_max || 65536)) { toast("文字太长：最多 " + human(st.text_max || 65536) + "，长内容请到「文件」分段传文件", true); return; }
    busy(1);
    post(JSON.stringify({ text: text }), "application/json", function (r) {
      sent(r, clearBox ? function () { $("fqClipText").value = ""; } : null);
    });
  }
  function sendImage(blob) {
    var st = S.settings || {}, type = String(blob.type || "").toLowerCase();
    if (type === "image/jpg") { type = "image/jpeg"; }
    if (!TYPES[type]) { toast("只支持 PNG / JPEG / WebP / GIF 图片", true); return; }
    if (blob.size > (st.image_max || 10485760)) { toast("图片太大：" + human(blob.size) + "，最多 " + human(st.image_max || 10485760) + "，大图请到「文件」分段传", true); return; }
    if (!blob.size) { toast("图片是空的", true); return; }
    busy(1);
    post(blob, type, function (r) { sent(r); });
  }
  function imagesOf(cd) {
    var out = [], i;
    if (!cd) { return out; }
    if (cd.files && cd.files.length) { for (i = 0; i < cd.files.length; i++) { if (/^image\//.test(cd.files[i].type)) { out.push(cd.files[i]); } } }
    else if (cd.items) { for (i = 0; i < cd.items.length; i++) { if (cd.items[i].kind === "file" && /^image\//.test(cd.items[i].type)) { var f = cd.items[i].getAsFile(); if (f) { out.push(f); } } } }
    return out;
  }
  // 粘贴：剪贴板里有文字就照常贴进框（Excel / Word 复制时也带一张图，这时要的是文字）；只有图片时直接发图片
  function onPaste(e, inBox) {
    var cd = e.clipboardData, imgs = imagesOf(cd), txt = "";
    try { txt = cd ? cd.getData("text/plain") : ""; } catch (x) { txt = ""; }
    if (imgs.length && !trim(txt)) {
      e.preventDefault();
      imgs.slice(0, 5).forEach(sendImage);
      if (imgs.length > 5) { toast("一次最多发 5 张", true); }
      return;
    }
    if (!inBox && trim(txt)) {
      e.preventDefault();
      var ta = $("fqClipText");
      ta.value = ta.value ? ta.value + "\n" + txt : txt;
      ta.focus();
      hint("已粘贴到框里，点「发送」");
    }
  }
  $("fqClipText").addEventListener("paste", function (e) { onPaste(e, true); });
  document.addEventListener("paste", function (e) {
    if (!active() || e.target === $("fqClipText")) { return; }
    var t = e.target;
    if (t && (t.tagName === "TEXTAREA" || t.tagName === "INPUT")) { return; }
    onPaste(e, false);
  });
  $("fqClipText").addEventListener("keydown", function (e) {
    if ((e.key === "Enter" || e.keyCode === 13) && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendText($("fqClipText").value, true); }
  });
  $("fqClipText").addEventListener("input", function () { if (!S.sending) { hint(""); } });
  $("fqClipSend").addEventListener("click", function () { sendText($("fqClipText").value, true); });

  function manual(msg) {
    toast(msg || "浏览器不让网页读剪贴板，请手动粘贴到框里再点「发送」", true);
    var ta = $("fqClipText");
    try { ta.focus(); } catch (e) {}
    hint("在框里长按或按 Ctrl/⌘+V 粘贴");
  }
  function readBlobText(b) {
    return new Promise(function (res, rej) {
      var fr = new FileReader();
      fr.onload = function () { res(String(fr.result || "")); };
      fr.onerror = function () { rej(fr.error); };
      fr.readAsText(b);
    });
  }
  function readClipboard() {
    var cb = navigator.clipboard;
    var viaText = function () { return cb.readText().then(function (t) { return { kind: "text", text: t }; }); };
    if (cb.read) {
      return cb.read().then(function (items) {
        var i, j, types, img = null, txt = null;
        for (i = 0; i < items.length; i++) {
          types = items[i].types || [];
          for (j = 0; j < types.length; j++) {
            if (!img && TYPES[types[j]]) { img = [items[i], types[j]]; }
            if (!txt && types[j] === "text/plain") { txt = items[i]; }
          }
        }
        if (txt) { return txt.getType("text/plain").then(readBlobText).then(function (t) { return trim(t) || !img ? { kind: "text", text: t } : img[0].getType(img[1]).then(function (b) { return { kind: "image", blob: b }; }); }); }
        if (img) { return img[0].getType(img[1]).then(function (b) { return { kind: "image", blob: b }; }); }
        return { kind: "text", text: "" };
      }, function (e) { if (cb.readText) { return viaText(); } throw e; });
    }
    return viaText();
  }
  $("fqClipPaste").addEventListener("click", function () {
    var cb = navigator.clipboard;
    if (!cb || (!cb.read && !cb.readText)) { manual(); return; }
    hint("正在读取剪贴板…");
    readClipboard().then(function (r) {
      hint("");
      if (r.kind === "image") { sendImage(r.blob); return; }
      if (!trim(r.text)) { manual("剪贴板里没有文字或图片，请手动粘贴"); return; }
      sendText(r.text, false);
    }, function () { hint(""); manual(); });
  });

  // 拖图片进来直接发
  var cin = $("fqCin"), dragN = 0;
  function hasFiles(e) { var t = e.dataTransfer && e.dataTransfer.types; if (!t) { return false; } for (var i = 0; i < t.length; i++) { if (t[i] === "Files") { return true; } } return false; }
  document.addEventListener("dragenter", function (e) { if (!active() || !hasFiles(e)) { return; } dragN++; cin.classList.add("over"); });
  document.addEventListener("dragleave", function () { if (!active()) { return; } dragN = Math.max(0, dragN - 1); if (!dragN) { cin.classList.remove("over"); } });
  document.addEventListener("dragover", function (e) { if (active() && hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  document.addEventListener("drop", function (e) {
    if (!active() || !hasFiles(e)) { return; }
    e.preventDefault(); dragN = 0; cin.classList.remove("over");
    var fs = e.dataTransfer.files, imgs = [], other = 0;
    for (var i = 0; i < fs.length; i++) { if (TYPES[String(fs[i].type).toLowerCase().replace("image/jpg", "image/jpeg")]) { imgs.push(fs[i]); } else { other++; } }
    imgs.slice(0, 5).forEach(sendImage);
    if (other) { toast("剪贴板只收图片（PNG / JPEG / WebP / GIF），其他文件请到「文件」分段上传", true); }
  });

  window.FQClip = { reload: function () { S.rev = null; if (active()) { load(); } } };
  /* 实时更新（2026-12-02）：别的设备 / Agent 往剪贴板发了、删了、置顶了，马上增量重读（不用等轮询）；不在剪贴板分段时不读 */
  WBC.onData(["clip"], function (changes) {
    if (!active() || document.hidden) { return; }
    if (changes.some(function (c) { return c.type === "all"; })) { S.rev = null; }
    load();
  });
  pushEp();
  if (active()) { setTab("clip"); }
})();
