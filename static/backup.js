/* 系统设置「备份与恢复」（2026-11-30，后端 wbcore/backup.py）。ES5，用 WBC（api/post/esc/toast）和 WBPop（3D 弹窗）。
 * 卡片：立即备份并下载（弹窗选内容）、从备份恢复（上传 zip → 校验 → 预览 → 二次确认 → 恢复）、自动备份设置、备份历史（下载 / 恢复 / 删除）。 */
(function () {
  "use strict";
  var card = document.getElementById("bk-card");
  if (!card || !window.WBC) { return; }
  var W = window.WBC, esc = W.esc;
  var body = card.querySelector(".widget-b");
  var D = null, mask = null, box = null, opener = null, polling = null, upXhr = null, preview = null, upSrc = null;
  var WD = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];

  function size(n) {
    n = +n || 0;
    if (n < 1024) { return n + " B"; }
    if (n < 1048576) { return (n / 1024).toFixed(1) + " KB"; }
    if (n < 1073741824) { return (n / 1048576).toFixed(1) + " MB"; }
    return (n / 1073741824).toFixed(2) + " GB";
  }
  function when(ts) {
    if (!ts) { return ""; }
    var d = new Date(ts * 1000);
    return d.getFullYear() + "-" + W.two(d.getMonth() + 1) + "-" + W.two(d.getDate()) + " " + W.two(d.getHours()) + ":" + W.two(d.getMinutes());
  }
  function catOf(id) {
    var cs = (D && D.categories) || [];
    for (var i = 0; i < cs.length; i++) { if (cs[i].id === id) { return cs[i]; } }
    return null;
  }

  /* ---------- 卡片 ---------- */
  function load() {
    return W.api("GET", "/api/backup/overview").then(function (d) { D = d; render(); }, function (e) {
      body.innerHTML = '<div class="meta">备份信息读不了：' + esc(e.message) + "</div>";
    });
  }
  /* 自动备份实际备的类别：后端算好的 settings.auto_categories（旧后端没有就按旧规则推） */
  function autoCats() {
    var a = D.settings.auto, ac = D.settings.auto_categories;
    if (ac && typeof ac.length === "number") { return ac; }
    return D.categories.filter(function (c) {
      return c.id === "files" ? a.include_files : c.id === "secrets" ? a.include_secrets : c.default;
    }).map(function (c) { return c.id; });
  }
  function autoText(a) {
    if (!a.enabled) { return "自动备份已关闭"; }
    var on = autoCats(), miss = [];
    D.categories.forEach(function (c) { if (!c.secret && !c.big && on.indexOf(c.id) < 0) { miss.push(c.label); } });
    return "自动备份：" + (a.freq === "weekly" ? "每" + WD[a.weekday] : "每天") + " " + esc(a.time) + " · 保留 " + a.keep + " 份" +
      ' · <span class="bk-ac-n">备份 ' + on.length + "/" + D.categories.length + " 类</span>" +
      (on.indexOf("files") >= 0 ? " · 含快传文件" : "") + (on.indexOf("secrets") >= 0 ? ' · <span class="bk-ac-sec">含密钥</span>' : "") +
      (miss.length ? '<small class="bk-ac-miss">不备：' + esc(miss.join("、")) + "</small>" : "");
  }
  function render() {
    var a = D.settings.auto, st = D.state || {}, h = [];
    h.push('<div class="bk-intro">把导图、待办、工作记录、聊天、插件配置等打成一个 zip 下载；换机器时在这里上传就能恢复。' +
      '默认不含密钥和登录信息。</div>');
    h.push('<div class="bk-acts"><button type="button" class="btn" data-bk="now">立即备份并下载</button>' +
      '<button type="button" data-bk="upload">从备份文件恢复…</button>' +
      '<input type="file" id="bkFile" accept=".zip,application/zip" hidden></div>');
    h.push('<div class="bk-auto"><div class="bk-auto-t">' + autoText(a) +
      (a.enabled && st.next ? '<small>下次 ' + when(st.next) + "</small>" : "") +
      '</div><button type="button" data-bk="auto">设置</button></div>');
    if (st.last_error && st.last_error.at && (!st.last_ok || st.last_ok.at < st.last_error.at)) {
      h.push('<div class="bk-err" role="alert">上次自动备份失败（' + when(st.last_error.at) + "）：" + esc(st.last_error.msg) + "</div>");
    } else if (st.last_ok && st.last_ok.at) {
      h.push('<div class="bk-ok">上次自动备份 ' + when(st.last_ok.at) + " 成功</div>");
    }
    var j = D.job || {};
    if (j.state === "running") { h.push('<div class="bk-run">' + esc(j.msg || "处理中…") + "</div>"); }
    h.push('<div class="bk-hist-h">备份历史<small>存在服务器 ' + esc(D.dir) + " · 剩余空间 " + size(D.limits.disk_free) + "</small></div>");
    if (!D.backups.length) {
      h.push('<div class="bk-empty">还没有备份</div>');
    } else {
      h.push('<div class="bk-list">');
      D.backups.forEach(function (b) {
        h.push('<div class="bk-row" data-name="' + W.escAttr(b.name) + '"><div class="bk-main"><div class="bk-nm">' + when(b.created) +
          ' <span class="bk-tag t-' + esc(b.trigger || "x") + '">' + esc(b.trigger_label || "备份") + "</span>" +
          (b.include_secrets ? '<span class="bk-tag sec">含密钥</span>' : "") + (b.include_files ? '<span class="bk-tag">含快传</span>' : "") +
          (b.ok === false ? '<span class="bk-tag bad">读不了</span>' : "") +
          '</div><div class="bk-sub">' + size(b.size) + " · " + esc((b.categories || []).filter(function (c) { return c.files; })
            .map(function (c) { return c.label; }).join("、") || "—") + "</div></div>" +
          '<div class="bk-ops"><a class="bk-b" href="/api/backup/download?name=' + encodeURIComponent(b.name) + '" download>下载</a>' +
          '<button type="button" data-bk="restore-from">恢复</button><button type="button" class="bk-del" data-bk="del">删除</button></div></div>');
      });
      h.push("</div>");
    }
    body.innerHTML = h.join("");
    if (j.state === "running") { poll(null); }
  }

  /* ---------- 弹窗 ---------- */
  function ensure() {
    if (mask) { return; }
    mask = document.createElement("div");
    mask.className = "cd-modal bk-modal";
    mask.innerHTML = '<div class="cd-modal-box bk-box wb-solid wb-glass" role="dialog" aria-modal="true" aria-labelledby="bkTitle"></div>';
    document.body.appendChild(mask);
    box = mask.firstChild;
    mask.addEventListener("mousedown", function (e) { if (e.target === mask && !box.getAttribute("data-busy")) { close(); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && mask.classList.contains("open") && !box.getAttribute("data-busy")) { close(); } });
    box.addEventListener("click", onClick);
    box.addEventListener("change", onChange);
  }
  function open(html, from) {
    ensure();
    box.innerHTML = html;
    box.removeAttribute("data-busy");
    if (!mask.classList.contains("open")) {
      opener = from || null;
      if (window.WBPop) { window.WBPop.open(mask, box, from); } else { mask.classList.add("open"); }
    }
    box.scrollTop = 0;
  }
  function close() {
    if (!mask) { return; }
    stopPoll();
    if (upXhr) { try { upXhr.abort(); } catch (e) {} upXhr = null; }
    if (window.WBPop) { window.WBPop.close(mask, box, opener); } else { mask.classList.remove("open"); }
    if (opener && opener.focus) { try { opener.focus(); } catch (e) {} }
  }
  function busy(on) { if (on) { box.setAttribute("data-busy", "1"); } else { box.removeAttribute("data-busy"); } }
  function progressHtml(title, msg, pct) {
    return '<h3 id="bkTitle">' + esc(title) + '</h3><div class="bk-prog"><div class="bk-bar"><i style="width:' +
      (pct == null ? 100 : Math.max(2, Math.min(100, pct))) + '%"' + (pct == null ? ' class="ind"' : "") + '></i></div>' +
      '<div class="bk-pmsg" id="bkMsg">' + esc(msg) + "</div></div>";
  }

  /* ---------- 立即备份 ---------- */
  function openNow(from) {
    var h = ['<h3 id="bkTitle">立即备份并下载</h3><div class="sub">勾选要放进备份的内容，生成后自动下载。</div><div class="bk-cats">'];
    D.categories.forEach(function (c) {
      if (c.secret || c.big) { return; }
      h.push('<label class="bk-cat"><input type="checkbox" data-cat="' + W.escAttr(c.id) + '"' + (c.default ? " checked" : "") + "><span><b>" + esc(c.label) +
        "</b><small>" + esc(c.desc) + " · " + size(c.bytes) + "</small></span></label>");
    });
    var f = catOf("files"), s = catOf("secrets");
    h.push("</div>");
    if (f) {
      h.push('<label class="bk-cat bk-opt"><input type="checkbox" data-cat="files"><span><b>包含快传文件</b><small>现在约 ' + size(f.bytes) + "（" +
        f.files + " 个文件）" + (f.bytes > 200 * 1048576 ? "，体积较大，下载会比较慢" : "") + "</small></span></label>");
    }
    if (s) {
      h.push('<label class="bk-cat bk-opt bk-sec"><input type="checkbox" data-cat="secrets"><span><b>包含密钥和登录信息</b><small>' + esc(s.desc) +
        '</small></span></label><div class="bk-warn" id="bkSecWarn" hidden>勾选后备份文件里有你的登录口令（哈希）、Agent 令牌和各种密钥：' +
        "谁拿到这个文件谁就能用它们。只在换机器时用，下载后妥善保管，用完删掉。</div>");
    }
    h.push('<div class="bk-foot"><button type="button" data-bk="close">取消</button><button type="button" class="btn" data-bk="go-create">开始备份</button></div>');
    open(h.join(""), from);
  }
  function startCreate() {
    var cats = [], sec = false, fil = false;
    box.querySelectorAll("input[data-cat]").forEach(function (i) {
      if (!i.checked) { return; }
      var c = i.getAttribute("data-cat");
      if (c === "secrets") { sec = true; } else if (c === "files") { fil = true; } else { cats.push(c); }
    });
    if (!cats.length && !fil && !sec) { W.toast("至少选一项", { err: true }); return; }
    if (fil) { cats.push("files"); }
    if (sec) { cats.push("secrets"); }
    open(progressHtml("立即备份并下载", "正在准备…", null));
    busy(true);
    W.post("/api/backup/create", { categories: cats, include_secrets: sec, include_files: fil }).then(function (r) {
      poll(function (j) {
        busy(false);
        if (j.state !== "done") { failBox("备份没完成", j.msg); return; }
        var b = j.result || {};
        download(b.name);
        open('<h3 id="bkTitle">备份好了</h3><div class="bk-done">' + esc(b.name) + " · " + size(b.size) +
          (b.include_secrets ? '<div class="bk-warn">这份备份含密钥和登录信息，请妥善保管。</div>' : "") +
          '<div class="sub">已开始下载；没反应的话点下面的按钮。</div></div><div class="bk-foot">' +
          '<a class="bk-b" href="/api/backup/download?name=' + encodeURIComponent(b.name) + '" download>再次下载</a>' +
          '<button type="button" class="btn" data-bk="close">完成</button></div>');
        load();
      });
    }, function (e) { busy(false); failBox("没开始备份", e.message); });
  }
  function download(name) {
    if (!name) { return; }
    var a = document.createElement("a");
    a.href = "/api/backup/download?name=" + encodeURIComponent(name);
    a.setAttribute("download", name);
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { a.parentNode && a.parentNode.removeChild(a); }, 1000);
  }
  function failBox(title, msg) {
    busy(false);
    open('<h3 id="bkTitle">' + esc(title) + '</h3><div class="bk-err">' + esc(msg || "出错了") +
      '</div><div class="bk-foot"><button type="button" class="btn" data-bk="close">知道了</button></div>');
  }

  /* ---------- 后台任务轮询 ---------- */
  function stopPoll() { if (polling) { clearTimeout(polling); polling = null; } }
  function poll(done) {
    stopPoll();
    var tick = function () {
      W.api("GET", "/api/backup/status").then(function (r) {
        var j = r.job || {};
        var m = document.getElementById("bkMsg");
        if (m && j.msg) { m.textContent = j.msg; }
        if (j.state === "running") { polling = setTimeout(tick, 700); return; }
        polling = null;
        if (done) { done(j); } else { load(); }
      }, function () { polling = setTimeout(tick, 2000); });
    };
    polling = setTimeout(tick, 400);
  }

  /* ---------- 上传恢复 ---------- */
  function pickFile() {
    var inp = document.getElementById("bkFile");
    if (inp) { inp.value = ""; inp.click(); }
  }
  function upload(file, from) {
    if (!/\.zip$/i.test(file.name)) { W.toast("请选择 .zip 备份文件", { err: true }); return; }
    if (file.size > D.limits.max_mb * 1048576) { W.toast("文件超过上限 " + D.limits.max_mb + " MB", { err: true }); return; }
    open(progressHtml("上传备份文件", "正在上传 " + file.name + "（" + size(file.size) + "）…", 0), from);
    busy(true);
    W.post("/api/backup/upload/init", { name: file.name, size: file.size }).then(function (r) {
      var uid = r.uid, chunk = r.chunk || 8388608, off = 0;
      var next = function () {
        var end = Math.min(file.size, off + chunk);
        upXhr = W.xhr("POST", "/api/backup/upload/chunk?uid=" + uid + "&offset=" + off, file.slice(off, end), function (j, status) {
          upXhr = null;
          if (!j || !j.ok) {
            if (j && j.received != null && status === 409) { off = j.received; next(); return; }
            failBox("上传失败", (j && j.msg) || ("服务器返回 " + status)); return;
          }
          off = j.received;
          var bar = box.querySelector(".bk-bar i"), m = document.getElementById("bkMsg");
          if (bar) { bar.style.width = Math.max(2, Math.round(off * 100 / file.size)) + "%"; }
          if (!j.done) { if (m) { m.textContent = "已上传 " + size(off) + " / " + size(file.size); } next(); return; }
          upSrc = { upload: uid };
          if (!j.job) { failBox("没开始校验", j.msg || "请稍后再试"); return; }
          open(progressHtml("校验备份文件", "正在校验（sha256、路径安全）…", null));
          busy(true);
          poll(showPreview);
        }, { ctype: "application/octet-stream", raw: true });
      };
      next();
    }, function (e) { failBox("上传失败", e.message); });
  }
  function inspectName(name, from) {
    open(progressHtml("校验备份", "正在校验 " + name + " …", null), from);
    busy(true);
    upSrc = { name: name };
    W.post("/api/backup/inspect", { name: name }).then(function () { poll(showPreview); }, function (e) { failBox("校验没开始", e.message); });
  }
  function showPreview(j) {
    busy(false);
    if (j.state !== "done") { failBox("这个备份不能恢复", j.msg); return; }
    preview = j.result;
    var p = preview, h = ['<h3 id="bkTitle">恢复备份</h3><div class="sub">备份时间 ' + esc(when(p.created) || p.created_text) +
      (p.app && p.app.commit ? " · 版本 " + esc(p.app.commit) : "") + " · 校验通过</div>"];
    h.push('<div class="bk-sub2">选择要恢复的内容（没勾的保持现状不动）：</div><div class="bk-cats">');
    p.categories.forEach(function (c) {
      h.push('<label class="bk-cat' + (c.secret ? " bk-sec" : "") + '"><input type="checkbox" data-rc="' + W.escAttr(c.id) + '"' + (c.secret ? "" : " checked") +
        "><span><b>" + esc(c.label) + "</b><small>备份里 " + c.items + " " + esc(c.unit) + " · " + size(c.bytes) +
        (c.secret ? " · 会把登录口令换成备份里的" : "") + "</small></span></label>");
    });
    h.push("</div>");
    if (!p.include_secrets) { h.push('<div class="bk-note">这个备份不含密钥和登录信息：恢复后保留这台机器现在的口令、令牌和各种密钥。</div>'); }
    if (p.skipped_count) { h.push('<div class="bk-note">有 ' + p.skipped_count + " 个文件这个版本不认识，会跳过。</div>"); }
    h.push('<div class="bk-foot"><button type="button" data-bk="close">取消</button><button type="button" class="btn" data-bk="confirm">下一步</button></div>');
    open(h.join(""));
  }
  function confirmStep() {
    var cats = [];
    box.querySelectorAll("input[data-rc]").forEach(function (i) { if (i.checked) { cats.push(i.getAttribute("data-rc")); } });
    if (!cats.length) { W.toast("至少选一项", { err: true }); return; }
    var h = ['<h3 id="bkTitle">确认覆盖？</h3><div class="sub">下面这些内容会被备份里的版本<b>整体替换</b>（这台机器上有、备份里没有的会被移走）：</div><ul class="bk-over">'];
    cats.forEach(function (id) {
      var pc = null, cur = catOf(id);
      preview.categories.forEach(function (c) { if (c.id === id) { pc = c; } });
      h.push("<li><b>" + esc(pc.label) + "</b>：现在 " + (cur ? cur.files : 0) + " 个文件 → 备份里 " + pc.files + " 个文件" +
        (id === "secrets" ? '<div class="bk-warn">登录口令会变成备份时的口令。</div>' : "") + "</li>");
    });
    h.push('</ul><div class="bk-note">恢复前会自动把当前状态先备份一份（在备份历史里，标「恢复前」），恢复错了可以用它恢复回来。</div>' +
      '<label class="bk-ack"><input type="checkbox" id="bkAck"> 我知道这些内容会被覆盖</label>' +
      '<div class="bk-foot"><button type="button" data-bk="back">上一步</button><button type="button" class="btn bk-danger" data-bk="do-restore" disabled data-cats="' +
      W.escAttr(cats.join(",")) + '">确认覆盖并恢复</button></div>');
    open(h.join(""));
  }
  function doRestore(cats) {
    open(progressHtml("正在恢复", "准备中…", null));
    busy(true);
    W.post("/api/backup/restore", { source: upSrc, categories: cats, confirm: true }).then(function () {
      poll(function (j) {
        busy(false);
        if (j.state !== "done") { failBox("恢复没完成", j.msg); load(); return; }
        var r = j.result || {};
        open('<h3 id="bkTitle">恢复好了</h3><div class="bk-done">已恢复：' + esc((r.labels || []).join("、")) +
          '<div class="sub">恢复前的状态已备份为 ' + esc(r.pre_backup) + "</div>" +
          (r.restart ? '<div class="bk-warn">有部分内容需要重启工作台服务后才完全生效。</div>' : "") +
          ((r.warnings || []).length ? '<div class="bk-note">' + esc(r.warnings.join("；")) + "</div>" : "") +
          '</div><div class="bk-foot"><button type="button" data-bk="close">关闭</button><button type="button" class="btn" data-bk="reload">刷新页面</button></div>');
        load();
      });
    }, function (e) { failBox("恢复没开始", e.message); });
  }

  /* ---------- 自动备份设置 ---------- */
  function openAuto(from) {
    var a = D.settings.auto, opts = "", on = autoCats();
    var has = function (id) { return on.indexOf(id) >= 0; };
    for (var i = 0; i < 7; i++) { opts += '<option value="' + i + '"' + (a.weekday === i ? " selected" : "") + ">" + WD[i] + "</option>"; }
    var h = ['<h3 id="bkTitle">自动备份</h3><div class="sub">按服务器时间定时生成，存在服务器 ' + esc(D.dir) + "；服务停着错过了，下次启动补做一次。</div>" +
      '<label class="bk-row2"><input type="checkbox" id="baOn"' + (a.enabled ? " checked" : "") + "> 开启自动备份</label>" +
      '<div class="bk-grid"><label>频率<select id="baFreq"><option value="daily"' + (a.freq === "daily" ? " selected" : "") + '>每天</option><option value="weekly"' +
      (a.freq === "weekly" ? " selected" : "") + '>每周</option></select></label>' +
      '<label id="baWdL"' + (a.freq === "weekly" ? "" : " hidden") + '>星期<select id="baWd">' + opts + "</select></label>" +
      '<label>时间<input type="time" id="baTime" value="' + W.escAttr(a.time) + '"></label>' +
      '<label>保留份数<input type="number" id="baKeep" min="' + D.limits.keep_min + '" max="' + D.limits.keep_max + '" value="' + a.keep + '"></label></div>' +
      '<div class="bk-sub2">每次自动备份包含（以后新加的常规类别会自动包含）：</div><div class="bk-cats" id="baCats">'];
    D.categories.forEach(function (c) {
      if (c.secret || c.big) { return; }
      h.push('<label class="bk-cat"><input type="checkbox" data-ac="' + W.escAttr(c.id) + '"' + (has(c.id) ? " checked" : "") + "><span><b>" + esc(c.label) +
        "</b><small>" + esc(c.desc) + " · " + size(c.bytes) + "</small></span></label>");
    });
    h.push("</div>");
    var f = catOf("files"), s = catOf("secrets");
    if (f) {
      h.push('<label class="bk-cat bk-opt"><input type="checkbox" data-ac="files" id="baFiles"' + (has("files") ? " checked" : "") +
        '><span><b>包含快传文件</b><small>现在约 ' + size(f.bytes) + "（" + f.files + " 个文件），每次自动备份都会带上，可能很大</small></span></label>");
    }
    if (s) {
      h.push('<label class="bk-cat bk-opt bk-sec"><input type="checkbox" data-ac="secrets" id="baSec"' + (has("secrets") ? " checked" : "") +
        "><span><b>包含密钥和登录信息</b><small>" + esc(s.desc) + '</small></span></label><div class="bk-warn" id="baSecWarn"' +
        (has("secrets") ? "" : " hidden") + ">勾选后每份自动备份里都有你的登录口令（哈希）、Agent 令牌和各种密钥：谁拿到备份文件谁就能用它们。</div>");
    }
    h.push('<label class="bk-row2"><input type="checkbox" id="baPush"' + (a.push_on_fail ? " checked" : "") + "> 失败时推送手机通知（要先在上面「手机通知」里开启）</label>" +
      '<div class="cd-msg" id="baMsg"></div><div class="bk-foot"><button type="button" data-bk="close">取消</button><button type="button" class="btn" data-bk="save-auto">保存</button></div>');
    open(h.join(""), from);
  }
  function saveAuto() {
    var v = function (id) { return document.getElementById(id); };
    var keep = parseInt(v("baKeep").value, 10), cats = [], m = v("baMsg");
    box.querySelectorAll("input[data-ac]").forEach(function (i) { if (i.checked) { cats.push(i.getAttribute("data-ac")); } });
    if (!cats.length) { m.textContent = "至少选一项"; m.className = "cd-msg bad"; W.toast("至少选一项", { err: true }); return; }
    var body = { auto: { enabled: v("baOn").checked, freq: v("baFreq").value, weekday: parseInt(v("baWd").value, 10), time: v("baTime").value,
      keep: keep, categories: cats, push_on_fail: v("baPush").checked } };
    W.post("/api/backup/settings", body).then(function () { close(); W.toast("已保存"); load(); }, function (e) {
      m.textContent = e.message; m.className = "cd-msg bad";
    });
  }

  /* ---------- 事件 ---------- */
  function onClick(e) {
    var b = e.target.closest ? e.target.closest("[data-bk]") : null;
    if (!b) { return; }
    var k = b.getAttribute("data-bk");
    if (k === "close") { close(); } else if (k === "go-create") { startCreate(); } else if (k === "confirm") { confirmStep(); } else if (k === "back") {
      showPreview({ state: "done", result: preview });
    } else if (k === "do-restore") { doRestore(b.getAttribute("data-cats").split(",")); } else if (k === "save-auto") { saveAuto(); } else if (k === "reload") {
      try { window.top.location.reload(); } catch (x) { location.reload(); }
    } else if (k === "del-yes") {
      var nm = b.getAttribute("data-name");
      W.post("/api/backup/delete", { name: nm }).then(function () { close(); W.toast("已删除"); load(); }, function (x) { failBox("没删掉", x.message); });
    }
  }
  function onChange(e) {
    var t = e.target;
    if (t.getAttribute("data-cat") === "secrets") { var w = document.getElementById("bkSecWarn"); if (w) { w.hidden = !t.checked; } }
    if (t.getAttribute("data-ac") === "secrets") { var w2 = document.getElementById("baSecWarn"); if (w2) { w2.hidden = !t.checked; } }
    if (t.id === "bkAck") { var go = box.querySelector("[data-bk=do-restore]"); if (go) { go.disabled = !t.checked; } }
    if (t.id === "baFreq") { document.getElementById("baWdL").hidden = t.value !== "weekly"; }
  }
  card.addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-bk]") : null;
    if (!b || !D) { return; }
    var k = b.getAttribute("data-bk"), row = b.closest(".bk-row"), name = row ? row.getAttribute("data-name") : "";
    if (k === "now") { openNow(b); } else if (k === "upload") { opener = b; pickFile(); } else if (k === "auto") { openAuto(b); } else if (k === "restore-from") {
      inspectName(name, b);
    } else if (k === "del") {
      open('<h3 id="bkTitle">删除备份</h3><div class="sub">删除 ' + esc(name) + "？删了就找不回来了。</div>" +
        '<div class="bk-foot"><button type="button" data-bk="close">取消</button><button type="button" class="btn bk-danger" data-bk="del-yes" data-name="' +
        W.escAttr(name) + '">删除</button></div>', b);
    }
  });
  card.addEventListener("change", function (e) {
    if (e.target.id === "bkFile" && e.target.files && e.target.files[0]) { upload(e.target.files[0], opener); }
  });
  load();
})();
