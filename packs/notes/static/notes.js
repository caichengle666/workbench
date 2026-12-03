/* 随手记页面（ES5）：快速记一条、列表（分类 chip / 标签 / 搜索 / 按月归档）、编辑器（Markdown + 服务端预览、
 * 自动保存 + 本机草稿、Ctrl/⌘+S、粘贴/上传图片、配乐）、公开分享（复制链接 / 二维码 / 系统分享、封面）、
 * 版本对比与采用、交给 Agent（WBHandoff）、管理分类和标签（分类可增删改排序，标签可改名合并删除）。弹窗全部 3D（WBPop，没加载到就直接显隐），手机上编辑器全屏。
 * 插入（2026-11-28）：工具栏「＋插入」→ 音乐（曲库/上传）、视频（上传）、链接嵌入、代码块；桌面是下拉菜单，手机是底部弹层。
 * 音视频分块上传（/api/jot/media/init + chunk），编辑器里的上传条显示进度，失败可重试（从断点续传）；拖放/粘贴文件同样走这里。
 * 预览里的代码块高亮/复制、音视频「同时只放一个」由 static/notes-code.js（window.NBCode）负责，公开页用的是同一份。 */
(function () {
  var app = document.getElementById("nbApp");
  if (!app || app.getAttribute("data-ready")) { return; }
  app.setAttribute("data-ready", "1");

  var CATS = {}, CATL = [], CATKEY = "";   // 当前分类（id → 名称 / 有序列表），每次读列表时按服务端配置更新
  var UNCAT = "未分类";
  (function () {
    var cs = app.querySelectorAll("#nbCats .chip");
    for (var i = 0; i < cs.length; i++) { var k = cs[i].getAttribute("data-cat"); if (k) { CATS[k] = cs[i].firstChild.nodeValue; CATL.push([k, CATS[k]]); } }
    CATKEY = JSON.stringify(CATL);
  })();
  var qOn = app.querySelector(".nb-qc.on");
  var S = { cat: app.getAttribute("data-cat") || "", q: "", tag: "", month: "", items: [], total: 0, offset: 0,
    wf: { customer: "", sub: "", due: "", from: "", to: "" }, loading: false, status: null, qcat: qOn ? qOn.getAttribute("data-cat") : "idea", focus: app.getAttribute("data-focus") || "", view: app.getAttribute("data-view") || "" };
  var ED = null;        // 当前编辑：{id, rev, item, dirty, saving, again, timer, pvTimer, closing}
  var LSQ = "nb_quick_v1", LSD = "nb_draft_v1:";

  function $(id) { return document.getElementById(id); }
  var esc = WBC.esc, two = WBC.two;   // 公共库 static/wb-common.js（外壳 head 加载）
  function hm(t) { return WBC.hm(t ? new Date(t * 1000) : new Date()); }
  function ftime(t) { var d = new Date(t * 1000); return WBC.ymd(d) + " " + WBC.hm(d); }
  function today() { return WBC.ymd(new Date()); }
  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { if (v == null) { localStorage.removeItem(k); } else { localStorage.setItem(k, v); } } catch (e) {} }
  function isMobile() { return window.matchMedia ? window.matchMedia("(max-width: 860px)").matches : window.innerWidth <= 860; }
  function toast(t, err) { WBC.toast(t, { id: "nbToast", cls: "nb-toast", ms: 2600, err: err }); }
  function api(method, url, body, cb, raw, ctype) { return WBC.xhr(method, url, body, cb, { raw: raw, ctype: ctype }); }
  function absUrl(u) { return /^https?:/.test(u) ? u : (location.protocol + "//" + location.host + u); }

  /* ---------- 弹窗 ---------- */
  function openDlg(id, from) {
    var m = $(id), b = m.firstElementChild;
    if (m.classList.contains("open")) { return; }
    m._from = from || null; m._back = document.activeElement;
    m.setAttribute("aria-hidden", "false");
    if (window.WBPop) { window.WBPop.open(m, b, from); } else { m.classList.add("open"); }
  }
  function closeDlg(id) {
    var m = $(id);
    if (!m.classList.contains("open")) { return; }
    if (id === "nbEdMask" && !closeEditorOk()) { return; }
    m.setAttribute("aria-hidden", "true");
    if (window.WBPop) { window.WBPop.close(m, m.firstElementChild, m._from); } else { m.classList.remove("open"); }
    try { if (m._back && m._back.focus && document.body.contains(m._back)) { m._back.focus(); } } catch (e) {}
  }
  ["nbEdMask", "nbShMask", "nbVsMask", "nbSgMask", "nbMgMask", "nbCfMask", "nbInMask"].forEach(function (id) {
    var m = $(id);
    m.addEventListener("click", function (e) {
      if (e.target === m || (e.target.closest && e.target.closest("[data-close]") && e.target.closest(".nb-mask") === m)) { closeDlg(id); }
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape") {
      if (insMenuOpen()) { insMenu(false); e.preventDefault(); return; }
      var top = ["nbCfMask", "nbInMask", "nbMgMask", "nbSgMask", "nbShMask", "nbVsMask", "nbEdMask"];
      for (var i = 0; i < top.length; i++) { if ($(top[i]).classList.contains("open")) { closeDlg(top[i]); e.preventDefault(); return; } }
    }
  });
  var cfFn = null;
  function confirmDlg(title, html, okText, fn, from) {
    $("nbCfTitle").textContent = title; $("nbCfBody").innerHTML = html; $("nbCfOk").textContent = okText || "确定";
    cfFn = fn; openDlg("nbCfMask", from);
  }
  $("nbCfOk").addEventListener("click", function () { var f = cfFn; cfFn = null; closeDlg("nbCfMask"); if (f) { f(); } });

  /* ---------- 列表 ---------- */
  function qs() {
    var p = ["limit=50", "offset=" + S.offset];
    if (S.cat) { p.push("cat=" + encodeURIComponent(S.cat)); }
    if (S.q) { p.push("q=" + encodeURIComponent(S.q)); }
    if (S.tag) { p.push("tag=" + encodeURIComponent(S.tag)); }
    if (S.month) { p.push("month=" + encodeURIComponent(S.month)); }
    if (S.cat === "work") { for (var k in S.wf) { if (S.wf[k]) { p.push(k + "=" + encodeURIComponent(S.wf[k])); } } }
    return p.join("&");
  }
  var listGen = 0;
  function load(more) {
    if (!more) { S.offset = 0; }
    var gen = ++listGen;
    S.loading = true;
    api("GET", "/api/jot/list?" + qs(), null, function (r) {
      if (gen !== listGen) { return; }
      S.loading = false;
      if (!r.ok) { $("nbList").innerHTML = '<div class="nb-empty wb-sub-pill err">' + esc(r.msg || "读不到列表") + '</div>'; return; }
      S.items = more ? S.items.concat(r.items) : r.items;
      S.total = r.total; S.offset = S.items.length;
      applyCats(r.cats);
      renderCounts(r); renderTags(r.tags); renderMonths(r.months); renderWrf(r.wr); renderList();
      if (S.focus) { var f = S.focus; S.focus = ""; openEditor(f, null, S.view); }
      else if (S.view === "new") {   // 首页「随手记」卡片的「写一篇」（2026-11-30）：直接打开新文章编辑器，地址里去掉 view=new 免得刷新又开
        S.view = "";
        try { var u = new URL(location.href); u.searchParams.delete("view"); history.replaceState(null, "", u.pathname + u.search + u.hash); } catch (e) {}
        openEditor("", null, "", { cat: S.cat || S.qcat || firstNoteCat() });
      }
    });
  }
  /* 分类按服务端配置重画：筛选 chip、快速记的分类、编辑器下拉框 */
  function applyCats(list) {
    if (!list) { return; }
    var key = JSON.stringify(list);
    if (key === CATKEY) { return; }
    CATKEY = key; CATL = list; CATS = {};
    list.forEach(function (c) { CATS[c[0]] = c[1]; });
    if (S.cat && !CATS[S.cat]) { S.cat = ""; }
    var h = '<button type="button" class="chip" data-cat="">全部<i></i></button>';
    list.forEach(function (c) { h += '<button type="button" class="chip" data-cat="' + esc(c[0]) + '">' + esc(c[1]) + '<i></i></button>'; });
    $("nbCats").innerHTML = h;
    if (!CATS[S.qcat]) { S.qcat = ""; for (var i = 0; i < list.length; i++) { if (list[i][0] !== "work") { S.qcat = list[i][0]; break; } } }
    var q = "";
    list.forEach(function (c) { q += '<button type="button" class="nb-qc" role="radio" aria-checked="false" data-cat="' + esc(c[0]) + '">' + esc(c[1]) + '</button>'; });
    app.querySelector(".nb-qcats").innerHTML = q;
    setQcat(S.qcat);
    var sel = $("nbEdCat"), keep = sel.value, o = "";
    list.forEach(function (c) { o += '<option value="' + esc(c[0]) + '">' + esc(c[1]) + '</option>'; });
    sel.innerHTML = o;
    if (ED && keep) { setEdCat(keep, ED.item); }
  }
  function firstNoteCat() { for (var i = 0; i < CATL.length; i++) { if (CATL[i][0] !== "work") { return CATL[i][0]; } } return ""; }
  /* 编辑器的分类下拉：已存的工作记录不能改分类；已存的随手记不能改成工作记录；分类已经不在了（异常数据）显示「未分类」 */
  function setEdCat(cat, it) {
    var sel = $("nbEdCat"), tmp = sel.querySelector("option[data-tmp]");
    if (tmp) { sel.removeChild(tmp); }
    if (cat && !CATS[cat]) {
      var op = document.createElement("option"); op.value = cat; op.textContent = UNCAT; op.setAttribute("data-tmp", "1"); sel.appendChild(op);
    }
    sel.value = cat;
    var saved = !!(it && it.id), w = sel.querySelector('option[value="work"]');
    sel.disabled = saved && cat === "work";
    if (w) { w.disabled = saved && cat !== "work"; }
    sel.title = saved ? (cat === "work" ? "工作记录单独存，不能改成别的分类" : "已保存的随手记不能改成工作记录") : "";
  }
  function renderCounts(r) {
    var bs = $("nbCats").querySelectorAll(".chip");
    for (var i = 0; i < bs.length; i++) {
      var k = bs[i].getAttribute("data-cat");
      bs[i].classList.toggle("on", k === S.cat);
      bs[i].querySelector("i").textContent = k ? (r.counts[k] ? " " + r.counts[k] : "") : (r.all ? " " + r.all : "");
    }
  }
  function renderTags(tags) {
    var h = "";
    (tags || []).slice(0, 24).forEach(function (t) {
      h += '<button type="button" class="nb-tag' + (t[0] === S.tag ? " on" : "") + '" data-tag="' + esc(t[0]) + '">#' + esc(t[0]) + ' <small>' + t[1] + '</small></button>';
    });
    if (S.tag && h.indexOf('data-tag="' + esc(S.tag) + '"') < 0) { h = '<button type="button" class="nb-tag on" data-tag="' + esc(S.tag) + '">#' + esc(S.tag) + '</button>' + h; }
    $("nbTags").innerHTML = h;
    $("nbTags").style.display = h ? "" : "none";
  }
  function renderMonths(ms) {
    var sel = $("nbMonth"), h = '<option value="">全部月份</option>', has = false;
    (ms || []).forEach(function (m) { if (m[0] === S.month) { has = true; } h += '<option value="' + esc(m[0]) + '">' + esc(m[0].replace("-", " 年 ") + " 月") + "（" + m[1] + "）</option>"; });
    if (S.month && !has) { h += '<option value="' + esc(S.month) + '">' + esc(S.month) + '</option>'; }
    sel.innerHTML = h; sel.value = S.month;
  }
  /* 工作记录筛选：只在「工作记录」分类显示，选项来自服务端 r.wr */
  function wfOpts(id, list, cur, all) {
    var h = '<option value="">' + all + '</option>', has = false;
    (list || []).forEach(function (x) { if (x[0] === cur) { has = true; } h += '<option value="' + esc(x[0]) + '">' + esc(x[0]) + '（' + x[1] + '）</option>'; });
    if (cur && !has) { h += '<option value="' + esc(cur) + '">' + esc(cur) + '</option>'; }
    $(id).innerHTML = h; $(id).value = cur;
  }
  function wfOn() { return S.wf.customer || S.wf.sub || S.wf.due || S.wf.from || S.wf.to; }
  function renderWrf(wr) {
    $("nbWrf").hidden = S.cat !== "work";
    if (S.cat !== "work" || !wr) { return; }
    wfOpts("nbWfCust", wr.customers, S.wf.customer, "全部客户 / 项目");
    wfOpts("nbWfSub", wr.subs, S.wf.sub, "全部工作分类");
    $("nbWfDue").value = S.wf.due; $("nbWfFrom").value = S.wf.from; $("nbWfTo").value = S.wf.to;
  }
  var ICO = {
    ed: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/></svg>',
    sh: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="18" cy="5" r="2.5"/><circle cx="6" cy="12" r="2.5"/><circle cx="18" cy="19" r="2.5"/><path d="M8.2 10.8l7.6-4.4M8.2 13.2l7.6 4.4"/></svg>',
    ag: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M9 14h.01M15 14h.01"/></svg>',
    del: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/></svg>'
  };
  function titleOf(it) { return it.title || (it.excerpt || "").slice(0, 40) || "（无标题）"; }
  function renderList() {
    var box = $("nbList");
    $("nbCount").textContent = S.total ? ("共 " + S.total + " 篇" + (S.q || S.tag || S.month || S.cat || (S.cat === "work" && wfOn()) ? "（已筛选）" : "")) : "";
    $("nbAskAll").disabled = !S.total;
    if (!S.items.length) {
      box.innerHTML = '<div class="nb-empty wb-sub-pill">' + (S.q || S.tag || S.month || S.cat ? "没有符合条件的" : "还没有随手记。上面直接写一句，Ctrl/⌘+S 就存好了。") + '</div>';
      $("nbMore").hidden = true; return;
    }
    var h = "", lastM = "";
    S.items.forEach(function (it) {
      var m = (it.date || "").slice(0, 7);
      if (m && m !== lastM) { lastM = m; h += '<div class="nb-month">' + esc(m.replace("-", " 年 ")) + ' 月</div>'; }
      var badges = "";
      if (it.sub) { badges += '<span class="nb-b">' + esc(it.sub) + '</span>'; }
      if (it.reminder) { badges += '<span class="nb-b' + (it.reminder < today() ? " warn" : "") + '">提醒 ' + esc(it.reminder) + '</span>'; }
      if (it.draft) { badges += '<span class="nb-b ag">草稿' + (it.by_name ? " · " + esc(it.by_name) : "") + '</span>'; }
      if (it.shared) { badges += '<span class="nb-b pub">公开 · ' + (it.views || 0) + ' 次</span>'; }
      if (it.song) { badges += '<span class="nb-b">♪ ' + esc(it.song) + '</span>'; }
      if (it.versions) { badges += '<span class="nb-b ag">' + it.versions + ' 个版本</span>'; }
      var tags = (it.tags || []).map(function (t) { return '<span class="nb-it-tag">#' + esc(t) + '</span>'; }).join("");
      h += '<article class="nb-item" data-id="' + esc(it.id) + '">' +
        '<div class="nb-it-h"><span class="nb-cat c-' + esc(it.cat) + '">' + esc(it.cat_name) + '</span><time>' + esc(it.date) + '</time>' + badges + '</div>' +
        '<button type="button" class="nb-it-main" data-act="open"><b class="nb-it-t">' + esc(titleOf(it)) + '</b>' +
        (it.hit ? '<span class="nb-it-x">' + esc(it.hit) + '</span>' : (it.title && it.excerpt ? '<span class="nb-it-x">' + esc(it.excerpt) + '</span>' : "")) + '</button>' +
        (tags ? '<div class="nb-it-tags">' + tags + '</div>' : "") +
        '<div class="nb-it-a"><button type="button" class="nb-ib" data-act="open" title="编辑" aria-label="编辑">' + ICO.ed + '<span>编辑</span></button>' +
        '<button type="button" class="nb-ib" data-act="share" title="公开分享" aria-label="公开分享">' + ICO.sh + '<span>分享</span></button>' +
        '<button type="button" class="nb-ib ag" data-act="ask" title="交给 Agent" aria-label="交给 Agent">' + ICO.ag + '<span>交给 Agent</span></button>' +
        '<button type="button" class="nb-ib del" data-act="del" title="删除" aria-label="删除">' + ICO.del + '</button></div></article>';
    });
    box.innerHTML = h;
    $("nbMore").hidden = S.items.length >= S.total;
  }
  function findItem(id) { for (var i = 0; i < S.items.length; i++) { if (S.items[i].id === id) { return S.items[i]; } } return null; }
  $("nbList").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-act]") : null;
    if (!b) { return; }
    var art = b.closest(".nb-item"), id = art && art.getAttribute("data-id");
    if (!id) { return; }
    var act = b.getAttribute("data-act"), it = findItem(id);
    if (act === "open") { openEditor(id, b); }
    else if (act === "share") { withItem(id, function (full) { openShare(full, b); }); }
    else if (act === "ask") { ask([it], b); }
    else if (act === "del") { askDelete(id, it ? titleOf(it) : "", it && it.cat === "work", b); }
  });
  $("nbCats").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest(".chip") : null;
    if (!b) { return; }
    S.cat = b.getAttribute("data-cat"); S.tag = ""; S.month = ""; S.wf = { customer: "", sub: "", due: "", from: "", to: "" }; load();
  });
  [["nbWfCust", "customer"], ["nbWfSub", "sub"], ["nbWfDue", "due"], ["nbWfFrom", "from"], ["nbWfTo", "to"]].forEach(function (x) {
    $(x[0]).addEventListener("change", function () { S.wf[x[1]] = this.value; load(); });
  });
  $("nbWfReset").addEventListener("click", function () { S.wf = { customer: "", sub: "", due: "", from: "", to: "" }; load(); });
  $("nbTags").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-tag]") : null;
    if (!b) { return; }
    var t = b.getAttribute("data-tag"); S.tag = S.tag === t ? "" : t; load();
  });
  $("nbMonth").addEventListener("change", function () { S.month = this.value; load(); });
  var sT = 0;
  $("nbSearch").addEventListener("input", function () { var v = this.value.replace(/^\s+|\s+$/g, ""); clearTimeout(sT); sT = setTimeout(function () { S.q = v; load(); }, 250); });
  $("nbMore").addEventListener("click", function () { load(true); });
  $("nbAskAll").addEventListener("click", function () {
    var x = S.items.slice(0, 20);
    if (x.length) { ask(x, this); }
  });

  function withItem(id, fn) {
    api("GET", "/api/jot/get?id=" + encodeURIComponent(id), null, function (r) {
      if (!r.ok) { toast(r.msg || "读不到这篇", true); load(); return; }
      fn(r.item);
    });
  }

  /* ---------- 交给 Agent ---------- */
  var TPL = null;
  function ask(items, from) {
    if (!window.WBHandoff) { toast("「交给 Agent」组件没加载到，刷新一下页面", true); return; }
    var objs = items.map(function (it) {
      return { type: "note", id: it.id, name: titleOf(it).slice(0, 120), summary: ((it.cat_name || CATS[it.cat] || UNCAT) + " · " + (it.date || "")).slice(0, 500) };
    });
    window.WBHandoff.open({ plugin: "notes", objects: objs, templates: TPL || [], title: "交给 Agent · 随手记", from: from,
      onDone: function () { toast("已交给 Agent，写回的新版本会通知你"); } });
  }

  /* ---------- 删除 ---------- */
  function askDelete(id, title, isWork, from) {
    confirmDlg("删除", "删除「" + esc(title || "这篇") + "」？" + (isWork ? "<br><b>这是一条工作记录，删除后工作记录里也不再有这一条。</b>" : "") +
      "<br>图片、公开链接和版本会一起删掉，不能恢复。", "删除", function () {
        api("POST", "/api/jot/delete", { id: id }, function (r) {
          if (!r.ok && r.msg !== "这篇不在了") { toast(r.msg || "没删掉", true); return; }
          toast("已删除");
          lsSet(LSD + id, null);
          if (ED && ED.id === id) { ED.dirty = false; ED.closing = true; closeDlg("nbEdMask"); ED = null; }
          load();
        });
      }, from);
  }

  /* ---------- 快速记一条 ---------- */
  var quick = $("nbQuick");
  quick.value = lsGet(LSQ) || "";
  function setQcat(c) {
    S.qcat = c;
    var bs = app.querySelectorAll(".nb-qc");
    for (var i = 0; i < bs.length; i++) { var on = bs[i].getAttribute("data-cat") === c; bs[i].classList.toggle("on", on); bs[i].setAttribute("aria-checked", on ? "true" : "false"); }
  }
  app.querySelector(".nb-qcats").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest(".nb-qc") : null; if (b) { setQcat(b.getAttribute("data-cat")); }
  });
  quick.addEventListener("input", function () { lsSet(LSQ, quick.value || null); $("nbQuickMsg").textContent = quick.value ? "草稿已存在本机" : ""; autoGrow(quick); });
  function autoGrow(t) { t.style.height = "auto"; t.style.height = Math.min(320, Math.max(76, t.scrollHeight + 2)) + "px"; }
  function quickSave() {
    var v = quick.value.replace(/^\s+|\s+$/g, "");
    if (!v) { $("nbQuickMsg").textContent = "写点什么再保存"; quick.focus(); return; }
    var p = { cat: S.qcat, title: "", body: v, tags: [] };
    if (S.qcat === "work") { p.fields = { work_date: today(), customer_project: "", category: "其他", content: v, result: "", next_step: "", reminder_date: "" }; }
    $("nbQuickMsg").textContent = "保存中…";
    $("nbQuickSave").disabled = true;
    api("POST", "/api/jot/save", p, function (r) {
      $("nbQuickSave").disabled = false;
      if (!r.ok) { $("nbQuickMsg").textContent = (r.msg || "没保存上") + "（草稿还在本机）"; return; }
      quick.value = ""; lsSet(LSQ, null); autoGrow(quick);
      $("nbQuickMsg").textContent = "已保存 " + hm();
      load();
    });
  }
  $("nbQuickSave").addEventListener("click", quickSave);
  quick.addEventListener("keydown", function (e) { if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S" || e.keyCode === 83)) { e.preventDefault(); quickSave(); } });
  $("nbQuickOpen").addEventListener("click", function () {
    var v = quick.value;
    openEditor("", this, "", { cat: S.qcat, body: v });
    if (v) { quick.value = ""; lsSet(LSQ, null); autoGrow(quick); }
  });
  $("nbNew").addEventListener("click", function () { openEditor("", this, "", { cat: S.cat || S.qcat || firstNoteCat() }); });

  /* ---------- 编辑器 ---------- */
  var body = $("nbEdBody"), pv = $("nbEdPv");
  function fieldsOf() {
    return { work_date: $("nbEdDate").value || today(), customer_project: $("nbEdTitle").value, category: $("nbWrSub").value || "其他",
      content: body.value, result: $("nbWrResult").value, next_step: $("nbWrNext").value, reminder_date: $("nbWrRemind").value };
  }
  function payload() {
    var p = { cat: $("nbEdCat").value, title: $("nbEdTitle").value, body: body.value, tags: $("nbEdTags").value, date: $("nbEdDate").value };
    if (ED.id) { p.id = ED.id; p.rev = ED.rev; }
    if (p.cat === "work") { p.fields = fieldsOf(); }
    return p;
  }
  function snapshot() { return JSON.stringify(payload()); }
  function setSt(t, cls) { var s = $("nbEdSt"); s.textContent = t; s.className = "nb-st" + (cls ? " " + cls : ""); }
  function fill(it, seed) {
    seed = seed || {};
    var cat = it ? it.cat : (seed.cat || firstNoteCat());
    setEdCat(cat, it);
    $("nbEdTitle").value = it ? (it.title || "") : (seed.title || "");
    body.value = it ? (it.body || "") : (seed.body || "");
    $("nbEdTags").value = it ? (it.tags || []).join(" ") : "";
    renderTagPick();
    $("nbEdDate").value = it ? (it.date || today()) : today();
    var f = (it && it.fields) || {};
    $("nbWrSub").value = f.category || "其他";
    $("nbWrRemind").value = f.reminder_date || "";
    $("nbWrResult").value = f.result || "";
    $("nbWrNext").value = f.next_step || "";
    catUi();
    renderSong(it && it.song);
    renderEdFoot(it);
    count();
  }
  function catUi() {
    var w = $("nbEdCat").value === "work";
    $("nbEdWork").hidden = !w;
    $("nbEdTitle").placeholder = w ? "客户 / 项目（可不写）" : "标题（可不写）";
    body.placeholder = w ? "工作内容（必填，支持 Markdown，最多 8000 字）。Ctrl/⌘+S 保存" : "正文，支持 Markdown。可以直接粘贴图片。Ctrl/⌘+S 保存";
    app.querySelector(".nb-f-date span").textContent = w ? "工作日期" : "日期";
  }
  function renderEdFoot(it) {
    var n = it && it.versions ? it.versions.length : 0;
    $("nbEdVers").textContent = n ? ("版本 " + n) : "版本";
    $("nbEdVers").classList.toggle("hot", n > 0);
    $("nbEdShare").textContent = it && it.share && it.share.on ? "已公开" : "分享";
  }
  function count() {
    var n = body.value.length, lim = $("nbEdCat").value === "work" ? 8000 : 100000;
    $("nbEdCnt").textContent = n + " 字" + (n > lim ? "（超过上限 " + lim + "）" : "");
    $("nbEdCnt").className = "nb-cnt" + (n > lim ? " err" : "");
  }
  function renderSong(s) {
    var box = $("nbEdSong");
    if (!s) { box.hidden = true; box.innerHTML = ""; return; }
    box.hidden = false;
    box.innerHTML = '<span>♪ 配乐：<b>' + esc(s.title) + '</b>' + (s.artist ? " · " + esc(s.artist) : "") + '</span><button type="button" class="nb-link" id="nbSongChange">换一首</button><button type="button" class="nb-link" id="nbSongDel">去掉</button>';
  }

  function openEditor(id, from, view, seed) {
    if (ED && $("nbEdMask").classList.contains("open")) { return; }
    ED = { id: id || "", rev: null, item: null, dirty: false, saving: false, again: false, timer: 0, pvTimer: 0, last: "" };
    $("nbEdBanner").hidden = true;
    setPane("edit");
    if (id) {
      setSt("读取中…");
      fill(null, { cat: "idea" });
      body.value = ""; body.disabled = true;
      openDlg("nbEdMask", from);
      withItem(id, function (it) {
        if (!ED || ED.id !== id) { return; }
        body.disabled = false;
        ED.item = it; ED.rev = it.rev;
        fill(it);
        ED.last = snapshot();
        setSt(it.draft ? ("Agent 草稿" + (it.by_name ? " · " + it.by_name : "") + "，改一下就算你的") : "已保存 " + hm(it.updated), it.draft ? "ag" : "ok");
        var d = lsGet(LSD + id);
        if (d) {
          try { d = JSON.parse(d); } catch (e) { d = null; }
          if (d && d.body !== it.body && d.at > (it.updated || 0)) {
            banner('本机有一份没保存上的草稿（' + ftime(d.at) + '）。<button type="button" class="nb-link" id="nbRestore">恢复它</button> <button type="button" class="nb-link" id="nbDropDraft">不要了</button>');
            $("nbRestore").onclick = function () { $("nbEdTitle").value = d.title || ""; body.value = d.body || ""; $("nbEdTags").value = d.tags || ""; $("nbEdBanner").hidden = true; changed(); };
            $("nbDropDraft").onclick = function () { lsSet(LSD + id, null); $("nbEdBanner").hidden = true; };
          } else { lsSet(LSD + id, null); }
        }
        try { body.setSelectionRange(0, 0); } catch (e) {}
        body.scrollTop = 0;
        preview(true);
        if (view === "versions") { openVersions(it, $("nbEdVers")); }
        else if (view === "share") { openShare(it, $("nbEdShare")); }
      });
    } else {
      body.disabled = false;
      fill(null, seed);
      ED.last = "";
      setSt("新的一篇，写了就自动保存");
      openDlg("nbEdMask", from);
      if (seed && seed.body) { changed(); }
      preview(true);
    }
    setTimeout(function () { try { var f = id ? body : (seed && seed.body ? body : $("nbEdTitle")); if (!(id && isMobile())) { f.focus(); } body.scrollTop = 0; } catch (e) {} }, 120);
  }
  function banner(html) { var b = $("nbEdBanner"); b.innerHTML = html; b.hidden = false; }
  function changed() {
    if (!ED) { return; }
    count();
    ED.dirty = true;
    var p = payload();
    lsSet(LSD + (ED.id || "new"), JSON.stringify({ title: p.title, body: p.body, tags: p.tags, at: Math.floor(Date.now() / 1000) }));
    clearTimeout(ED.timer);
    if (ED.stale) { setSt("未保存（这篇在别处改过，保存时再选）", "warn"); preview(false); return; }   // 实时更新：别处改过时不自动保存，等用户选
    setSt("未保存", "warn");
    ED.timer = setTimeout(function () { save(); }, 1500);
    preview(false);
  }
  ["nbEdTitle", "nbEdTags", "nbEdDate", "nbWrSub", "nbWrRemind", "nbWrResult", "nbWrNext"].forEach(function (id) {
    $(id).addEventListener("input", changed); $(id).addEventListener("change", changed);
  });
  body.addEventListener("input", changed);
  $("nbEdCat").addEventListener("change", function () { catUi(); changed(); });

  function save(cb) {
    if (!ED) { if (cb) { cb(true); } return; }
    clearTimeout(ED.timer);
    var p = payload();
    var blank = !p.title.replace(/\s/g, "") && !p.body.replace(/\s/g, "");
    if (p.cat === "work" && !p.body.replace(/\s/g, "")) { blank = true; }
    if (blank) {
      if (ED.dirty) { setSt(p.cat === "work" ? "工作内容必填，写了才保存" : "写点什么才保存", "warn"); }
      if (cb) { cb(!ED.id || !ED.dirty); }
      return;
    }
    if (ED.saving) { ED.again = true; if (cb) { ED.after = (ED.after || []).concat([cb]); } return; }
    var snap = JSON.stringify(p);
    if (ED.id && snap === ED.last && !ED.dirty) { if (cb) { cb(true); } return; }
    ED.saving = true; ED.dirty = false;
    setSt("保存中…");
    var mine = ED;
    api("POST", "/api/jot/save", p, function (r, code) {
      if (mine !== ED) { return; }
      ED.saving = false;
      var waiters = ED.after || []; ED.after = null;
      if (cb) { waiters.unshift(cb); }
      if (r.ok) {
        var wasNew = !ED.id;
        ED.item = r.item; ED.id = r.item.id; ED.rev = r.item.rev; ED.last = snap; ED.stale = 0;
        if (wasNew) { lsSet(LSD + "new", null); setEdCat(r.item.cat, r.item); }
        if (tagsChanged(r.item.tags)) { loadTags(); }
        if (!ED.dirty) { lsSet(LSD + ED.id, null); setSt("已保存 " + hm(), "ok"); }
        renderEdFoot(r.item);
        refreshRow();
      } else if (code === 409 && r.conflict) {
        ED.dirty = true;
        setSt("有冲突", "err");
        banner('这篇在别的窗口或设备上改过了（' + esc(hm(r.item.updated)) + '）。<button type="button" class="nb-link" id="nbUseMine">用我这份覆盖</button> <button type="button" class="nb-link" id="nbUseTheirs">载入那边的</button>');
        $("nbUseMine").onclick = function () { ED.rev = r.item.rev; ED.stale = 0; $("nbEdBanner").hidden = true; ED.dirty = true; save(); };
        $("nbUseTheirs").onclick = function () { ED.item = r.item; ED.rev = r.item.rev; ED.stale = 0; fill(r.item); ED.last = snapshot(); ED.dirty = false; lsSet(LSD + ED.id, null); $("nbEdBanner").hidden = true; setSt("已载入", "ok"); preview(true); };
        waiters.forEach(function (f) { f(false); }); return;
      } else {
        ED.dirty = true;
        setSt((r.net ? "网络不通" : (r.msg || "没保存上")) + "，草稿在本机", "err");
        if (r.net || code >= 500) { clearTimeout(ED.timer); ED.timer = setTimeout(function () { save(); }, 5000); }
        waiters.forEach(function (f) { f(false, r.msg); }); return;
      }
      if (ED.again) { ED.again = false; ED.dirty = true; save(); }
      waiters.forEach(function (f) { f(true); });
    });
  }
  var rrT = 0;
  function refreshRow() { clearTimeout(rrT); rrT = setTimeout(function () { load(); }, 600); }
  function closeEditorOk() {
    if (!ED || ED.closing) { return true; }
    if (ED.dirty || ED.saving) {
      save(function (ok) {
        if (ok) { ED.closing = true; closeDlg("nbEdMask"); ED = null; }
        else { toast("还没保存上，草稿留在本机了", true); }
      });
      return false;
    }
    ED = null;
    return true;
  }
  $("nbEdDone").addEventListener("click", function () { closeDlg("nbEdMask"); });
  document.addEventListener("keydown", function (e) {
    if ((e.ctrlKey || e.metaKey) && (e.key === "s" || e.key === "S" || e.keyCode === 83) && ED && $("nbEdMask").classList.contains("open")) {
      e.preventDefault(); ED.dirty = true; save(function (ok) { if (ok) { toast("已保存"); } });
    }
  });
  function needSaved(fn) {
    if (ED && ED.id && !ED.dirty && !ED.saving) { fn(ED.item); return; }
    save(function (ok, msg) {
      if (ok && ED && ED.id) { fn(ED.item); } else { toast(msg || "先写点内容，存好了再操作", true); }
    });
  }
  $("nbEdVers").addEventListener("click", function () { var b = this; needSaved(function () { withItem(ED.id, function (it) { openVersions(it, b); }); }); });
  $("nbEdShare").addEventListener("click", function () { var b = this; needSaved(function () { withItem(ED.id, function (it) { openShare(it, b); }); }); });
  $("nbEdAsk").addEventListener("click", function () { var b = this; needSaved(function (it) { ask([{ id: it.id, title: it.title, excerpt: body.value.slice(0, 40), cat: it.cat, date: it.date }], b); }); });
  $("nbEdDel").addEventListener("click", function () {
    if (!ED.id) { ED.dirty = false; lsSet(LSD + "new", null); ED.closing = true; closeDlg("nbEdMask"); ED = null; return; }
    askDelete(ED.id, $("nbEdTitle").value || body.value.slice(0, 20), $("nbEdCat").value === "work", this);
  });

  /* ---------- 编辑器里的已有标签：点一下加上 ---------- */
  var TAGS = null, tagsX = null;
  function loadTags(cb) {
    if (tagsX) { try { tagsX.abort(); } catch (e) {} }
    tagsX = api("GET", "/api/jot/tags", null, function (r) {
      tagsX = null;
      if (r.ok) { TAGS = r.tags; renderTagPick(); if ($("nbMgMask").classList.contains("open") && MG.seg === "tags") { renderMg(); } }
      if (cb) { cb(r); }
    });
  }
  function tagsChanged(tags) {
    if (!TAGS) { return false; }
    var have = {}; TAGS.forEach(function (t) { have[t[0].toLowerCase()] = 1; });
    for (var i = 0; i < (tags || []).length; i++) { if (!have[tags[i].toLowerCase()]) { return true; } }
    return false;
  }
  function curTags() {
    return $("nbEdTags").value.split(/[,，;；\s#]+/).filter(function (t) { return !!t; });
  }
  function renderTagPick() {
    var box = $("nbEdTagPick");
    if (!TAGS) { box.hidden = true; return; }
    var cur = {}; curTags().forEach(function (t) { cur[t.toLowerCase()] = 1; });
    var h = "";
    TAGS.slice(0, 60).forEach(function (t) {
      if (cur[t[0].toLowerCase()]) { return; }
      h += '<button type="button" class="nb-tag" data-pick="' + esc(t[0]) + '">#' + esc(t[0]) + '</button>';
    });
    box.innerHTML = h ? '<span class="nb-tagpick-l">已有标签</span>' + h : "";
    box.hidden = !h;
  }
  $("nbEdTagPick").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-pick]") : null; if (!b) { return; }
    var t = b.getAttribute("data-pick"), inp = $("nbEdTags"), v = inp.value.replace(/[\s,，;；]+$/, "");
    inp.value = (v ? v + " " : "") + t;
    renderTagPick(); changed();
  });
  $("nbEdTags").addEventListener("input", function () { renderTagPick(); });

  /* ---------- 管理：分类 / 标签 ---------- */
  var MG = { seg: "cats", cats: null, max: 30, nameMax: 12, edit: "", busy: false };
  $("nbManage").addEventListener("click", function () {
    MG.edit = ""; openDlg("nbMgMask", this); setMgSeg(MG.seg); loadMg();
  });
  function setMgSeg(seg) {
    MG.seg = seg; MG.edit = "";
    var as = app.querySelectorAll(".nb-mg-tabs a");
    for (var i = 0; i < as.length; i++) { as[i].classList.toggle("on", as[i].getAttribute("data-seg") === seg); }
    renderMg();
  }
  app.querySelector(".nb-mg-tabs").addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[data-seg]") : null; if (!a) { return; }
    e.preventDefault(); setMgSeg(a.getAttribute("data-seg"));
  });
  function loadMg() {
    api("GET", "/api/jot/cats", null, function (r) {
      if (!r.ok) { $("nbMgBody").innerHTML = '<div class="nb-empty wb-sub-pill err">' + esc(r.msg || "读不到分类") + '</div>'; return; }
      MG.cats = r.cats; MG.max = r.max; MG.nameMax = r.name_max || 12; renderMg();
    });
    loadTags();
  }
  function renderMg() {
    var b = $("nbMgBody"), h = "";
    if (MG.seg === "cats") {
      if (!MG.cats) { b.innerHTML = '<div class="nb-empty wb-sub-pill">正在读…</div>'; return; }
      h += '<form class="nb-mg-add" id="nbMgAdd"><input id="nbMgNew" maxlength="' + MG.nameMax + '" placeholder="新分类名称，如：学习笔记" aria-label="新分类名称">' +
        '<button type="submit" class="nb-btn pri sm"' + (MG.cats.length >= MG.max ? " disabled" : "") + '>添加</button></form>';
      h += '<p class="nb-tip">' + MG.cats.length + ' / ' + MG.max + ' 个分类，名称最多 ' + MG.nameMax + ' 个字。「工作记录」可以改名，不能删除。</p><div class="nb-mg-list">';
      MG.cats.forEach(function (c, i) {
        var id = esc(c.id);
        h += '<div class="nb-mg-row" data-id="' + id + '">';
        if (MG.edit === c.id) {
          h += '<input class="nb-mg-in" id="nbMgIn" maxlength="' + MG.nameMax + '" value="' + esc(c.name) + '" aria-label="新名称">' +
            '<span class="nb-mg-a"><button type="button" class="nb-btn sm pri" data-mg="save">保存</button><button type="button" class="nb-btn sm" data-mg="cancel">取消</button></span>';
        } else {
          h += '<span class="nb-mg-n"><b>' + esc(c.name) + '</b><small>' + c.count + ' 篇' + (c.fixed ? " · 固定" : "") + '</small></span>' +
            '<span class="nb-mg-a"><button type="button" class="nb-ib" data-mg="up" title="上移" aria-label="上移"' + (i ? "" : " disabled") + '>↑</button>' +
            '<button type="button" class="nb-ib" data-mg="down" title="下移" aria-label="下移"' + (i < MG.cats.length - 1 ? "" : " disabled") + '>↓</button>' +
            '<button type="button" class="nb-btn sm" data-mg="rename">改名</button>' +
            (c.fixed ? "" : '<button type="button" class="nb-btn sm danger" data-mg="del">删除</button>') + '</span>';
        }
        h += '</div>';
      });
      b.innerHTML = h + '</div>';
    } else {
      if (!TAGS) { b.innerHTML = '<div class="nb-empty wb-sub-pill">正在读…</div>'; return; }
      if (!TAGS.length) { b.innerHTML = '<div class="nb-empty wb-sub-pill">还没有标签。写文章时在「标签」里填上就有了。</div>'; return; }
      h += '<p class="nb-tip">共 ' + TAGS.length + ' 个标签。改成已有的名字就是合并；删除只是把标签从文章上去掉，文章不动。工作记录的标签一起处理。</p><div class="nb-mg-list">';
      TAGS.forEach(function (t) {
        h += '<div class="nb-mg-row" data-tag="' + esc(t[0]) + '">';
        if (MG.edit === "#" + t[0]) {
          h += '<input class="nb-mg-in" id="nbMgIn" maxlength="24" value="' + esc(t[0]) + '" aria-label="新标签名">' +
            '<span class="nb-mg-a"><button type="button" class="nb-btn sm pri" data-mg="tsave">保存</button><button type="button" class="nb-btn sm" data-mg="cancel">取消</button></span>';
        } else {
          h += '<span class="nb-mg-n"><b>#' + esc(t[0]) + '</b><small>' + t[1] + ' 篇</small></span>' +
            '<span class="nb-mg-a"><button type="button" class="nb-btn sm" data-mg="trename">改名</button><button type="button" class="nb-btn sm danger" data-mg="tdel">删除</button></span>';
        }
        h += '</div>';
      });
      b.innerHTML = h + '</div>';
    }
    var inp = $("nbMgIn");
    if (inp) { try { inp.focus(); inp.select(); } catch (e) {} }
  }
  function catsCall(p, okMsg, cb) {
    if (MG.busy) { return; }
    MG.busy = true;
    api("POST", "/api/jot/cats", p, function (r) {
      MG.busy = false;
      if (!r.ok) { toast(r.msg || "没改成", true); if (r.cats) { MG.cats = r.cats; } loadMg(); return; }
      MG.cats = r.cats; MG.edit = ""; renderMg();
      if (okMsg) { toast(okMsg); }
      if (cb) { cb(r); }
      load();
      api("GET", "/api/jot/status", null, function (x) { if (x.ok) { TPL = x.templates; } });   // 模板里的分类名跟着变
    });
  }
  function tagsCall(p, okMsg) {
    if (MG.busy) { return; }
    MG.busy = true;
    api("POST", "/api/jot/tags", p, function (r) {
      MG.busy = false;
      if (!r.ok) { toast(r.msg || "没改成", true); return; }
      TAGS = r.tags; MG.edit = ""; renderMg(); renderTagPick();
      toast(okMsg + "（" + r.changed + " 篇）");
      if (S.tag && p.tag && S.tag.toLowerCase() === p.tag.toLowerCase()) { S.tag = p.to || ""; }
      load();
    });
  }
  function catById(id) { for (var i = 0; i < (MG.cats || []).length; i++) { if (MG.cats[i].id === id) { return MG.cats[i]; } } return null; }
  $("nbMgBody").addEventListener("submit", function (e) {
    e.preventDefault();
    var v = $("nbMgNew").value.replace(/^\s+|\s+$/g, "");
    if (!v) { toast("先写分类名称", true); $("nbMgNew").focus(); return; }
    catsCall({ action: "add", name: v }, "已添加「" + v + "」");
  });
  $("nbMgBody").addEventListener("keydown", function (e) {
    if (e.target.id !== "nbMgIn") { return; }
    if (e.key === "Enter") { e.preventDefault(); var s = $("nbMgBody").querySelector('[data-mg="save"],[data-mg="tsave"]'); if (s) { s.click(); } }
    else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); MG.edit = ""; renderMg(); }
  });
  $("nbMgBody").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-mg]") : null; if (!b || b.disabled) { return; }
    var row = b.closest(".nb-mg-row"), act = b.getAttribute("data-mg");
    var id = row && row.getAttribute("data-id"), tag = row && row.getAttribute("data-tag");
    if (act === "cancel") { MG.edit = ""; renderMg(); return; }
    if (act === "up" || act === "down") { catsCall({ action: "move", id: id, delta: act === "up" ? -1 : 1 }); return; }
    if (act === "rename") { MG.edit = id; renderMg(); return; }
    if (act === "trename") { MG.edit = "#" + tag; renderMg(); return; }
    if (act === "save") {
      var nv = $("nbMgIn").value.replace(/^\s+|\s+$/g, "");
      var c0 = catById(id);
      if (c0 && nv === c0.name) { MG.edit = ""; renderMg(); return; }
      catsCall({ action: "rename", id: id, name: nv }, "已改名");
      return;
    }
    if (act === "del") {
      var c = catById(id); if (!c) { return; }
      if (!c.count) {
        confirmDlg("删除分类", "删除分类「" + esc(c.name) + "」？这个分类下没有文章。", "删除", function () { catsCall({ action: "delete", id: id }, "已删除分类"); }, b);
        return;
      }
      var opts = "";
      MG.cats.forEach(function (x) { if (x.id !== id && !x.fixed) { opts += '<option value="' + esc(x.id) + '">' + esc(x.name) + '</option>'; } });
      if (!opts) { toast("没有别的分类可以搬，先新建一个", true); return; }
      confirmDlg("删除分类", "「" + esc(c.name) + "」下有 <b>" + c.count + "</b> 篇，删除前要先搬到：" +
        '<label class="nb-f nb-mg-to"><span>搬到</span><select id="nbMgTo" class="nb-sel" aria-label="搬到哪个分类">' + opts + '</select></label>' +
        '<span class="nb-tip">文章内容不变，只换分类。「工作记录」单独存，不能搬进去。</span>', "搬过去并删除", function () {
          var to = $("nbMgTo").value;
          catsCall({ action: "delete", id: id, to: to }, "已删除，" + c.count + " 篇搬到「" + (CATS[to] || "") + "」");
        }, b);
      return;
    }
    if (act === "tsave") {
      var tv = $("nbMgIn").value.replace(/^[\s#]+|\s+$/g, "");
      if (!tv) { toast("标签不能为空", true); return; }
      if (tv === tag) { MG.edit = ""; renderMg(); return; }
      var exists = TAGS.some(function (t) { return t[0].toLowerCase() === tv.toLowerCase() && t[0].toLowerCase() !== tag.toLowerCase(); });
      if (exists) {
        confirmDlg("合并标签", "已经有 #" + esc(tv) + " 了，把 #" + esc(tag) + " 合并进去？", "合并", function () { tagsCall({ action: "rename", tag: tag, to: tv }, "已合并"); }, b);
      } else { tagsCall({ action: "rename", tag: tag, to: tv }, "已改名"); }
      return;
    }
    if (act === "tdel") {
      confirmDlg("删除标签", "把 #" + esc(tag) + " 从所有文章（含工作记录）上去掉？文章本身不删。", "删除标签", function () { tagsCall({ action: "delete", tag: tag }, "已删除标签"); }, b);
    }
  });

  /* 预览：桌面并排实时，手机切换 */
  var pvX = null;
  function preview(now) {
    if (!ED) { return; }
    if (isMobile() && !$("nbPanes").classList.contains("show-pv")) { return; }
    clearTimeout(ED.pvTimer);
    ED.pvTimer = setTimeout(function () {
      if (pvX) { try { pvX.abort(); } catch (e) {} }
      if (!body.value.replace(/\s/g, "")) { pv.innerHTML = '<p class="nb-pv-empty">预览会显示在这里</p>'; return; }
      pvX = api("POST", "/api/jot/render", { body: body.value }, function (r) {
        pvX = null;
        if (r.ok) { setPv(r.html); } else if (!r.net) { pv.innerHTML = '<p class="nb-pv-empty">' + esc(r.msg || "预览失败") + '</p>'; }
      });
    }, now ? 0 : 400);
  }
  /* 预览：同一个媒体块（音视频/嵌入）原样保留旧节点，打字时正在放的不会被打断、iframe 不重载 */
  function setPv(html) {
    var keep = {}, olds = pv.querySelectorAll(".md-media");
    for (var i = 0; i < olds.length; i++) { if (olds[i]._k) { (keep[olds[i]._k] = keep[olds[i]._k] || []).push(olds[i]); } }
    pv.innerHTML = html;
    var news = pv.querySelectorAll(".md-media");
    for (var j = 0; j < news.length; j++) {
      var k = news[j].outerHTML, o = keep[k] && keep[k].shift();
      if (o) { news[j].parentNode.replaceChild(o, news[j]); } else { news[j]._k = k; }
    }
    if (window.NBCode) { window.NBCode.enhance(pv); window.NBCode.media(pv); }
  }
  function setPane(p) {
    $("nbPanes").classList.toggle("show-pv", p === "pv");
    var as = app.querySelectorAll(".nb-mtabs a");
    for (var i = 0; i < as.length; i++) { as[i].classList.toggle("on", as[i].getAttribute("data-pane") === p); }
    if (p === "pv") { preview(true); }
  }
  app.querySelector(".nb-mtabs").addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[data-pane]") : null; if (!a) { return; }
    e.preventDefault(); setPane(a.getAttribute("data-pane"));
  });

  /* 格式按钮 */
  function wrapSel(pre, post, ph) {
    var s = body.selectionStart, e = body.selectionEnd, v = body.value, sel = v.slice(s, e) || ph;
    body.value = v.slice(0, s) + pre + sel + post + v.slice(e);
    body.focus(); body.selectionStart = s + pre.length; body.selectionEnd = s + pre.length + sel.length; changed();
  }
  function linePrefix(pfx) {
    var s = body.selectionStart, e = body.selectionEnd, v = body.value;
    var a = v.lastIndexOf("\n", s - 1) + 1, b = v.indexOf("\n", e); if (b < 0) { b = v.length; }
    var lines = v.slice(a, b).split("\n").map(function (l, i) { return (typeof pfx === "function" ? pfx(i) : pfx) + l; });
    body.value = v.slice(0, a) + lines.join("\n") + v.slice(b);
    body.focus(); changed();
  }
  function insertText(t) {
    var s = body.selectionStart, e = body.selectionEnd, v = body.value;
    var pre = s > 0 && v.charAt(s - 1) !== "\n" ? "\n" : "";
    body.value = v.slice(0, s) + pre + t + "\n" + v.slice(e);
    body.selectionStart = body.selectionEnd = s + pre.length + t.length + 1;
    changed();
  }
  app.querySelector(".nb-tbs").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-md]") : null; if (!b) { return; }
    var k = b.getAttribute("data-md");
    if (k === "b") { wrapSel("**", "**", "粗体"); }
    else if (k === "i") { wrapSel("*", "*", "斜体"); }
    else if (k === "code") { wrapSel("`", "`", "代码"); }
    else if (k === "link") { wrapSel("[", "](https://)", "链接文字"); }
    else if (k === "h") { linePrefix("## "); }
    else if (k === "ul") { linePrefix("- "); }
    else if (k === "ol") { linePrefix(function (i) { return (i + 1) + ". "; }); }
    else if (k === "q") { linePrefix("> "); }
  });

  /* 图片：粘贴 / 选择 */
  function uploadImages(files) {
    var list = [];
    for (var i = 0; i < files.length; i++) { if (/^image\//.test(files[i].type || "")) { list.push(files[i]); } }
    if (!list.length) { return false; }
    var left = list.length;
    setSt("正在上传 " + left + " 张图片…");
    list.forEach(function (f) {
      if (f.size > 10 * 1024 * 1024) { toast("「" + (f.name || "图片") + "」超过 10MB", true); left--; return; }
      var x = new XMLHttpRequest();
      x.open("POST", "/api/jot/img/upload" + (ED && ED.id ? "?owner=" + encodeURIComponent(ED.id) : ""));
      x.setRequestHeader("X-WB", "1");
      x.setRequestHeader("Content-Type", "application/octet-stream");
      x.onload = function () {
        var r = null; try { r = JSON.parse(x.responseText); } catch (e) {}
        left--;
        if (r && r.ok) { insertText(r.markdown); } else { toast((r && r.msg) || ("图片没传上（" + x.status + "）"), true); }
        if (!left) { setSt("图片已插入", "ok"); }
      };
      x.onerror = function () { left--; toast("网络不通，图片没传上", true); };
      x.send(f);
    });
    return true;
  }
  body.addEventListener("paste", function (e) {
    var cd = e.clipboardData; if (!cd || !cd.items) { return; }
    var fs = [];
    for (var i = 0; i < cd.items.length; i++) { if (cd.items[i].kind === "file") { var f = cd.items[i].getAsFile(); if (f) { fs.push(f); } } }
    if (!fs.length) { return; }
    var md_ = mediaFiles(fs);
    if (md_.length) { e.preventDefault(); md_.forEach(function (x) { upMedia(x[0], x[1]); }); }
    if (uploadImages(fs)) { e.preventDefault(); }
  });
  body.addEventListener("dragover", function (e) { if (e.dataTransfer && e.dataTransfer.types && Array.prototype.indexOf.call(e.dataTransfer.types, "Files") >= 0) { e.preventDefault(); } });
  body.addEventListener("drop", function (e) {
    if (!(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length)) { return; }
    var fs = e.dataTransfer.files, md_ = mediaFiles(fs);
    if (md_.length) { e.preventDefault(); md_.forEach(function (x) { upMedia(x[0], x[1]); }); }
    if (uploadImages(fs)) { e.preventDefault(); }
  });
  $("nbImgBtn").addEventListener("click", function () { $("nbImgInput").click(); });
  $("nbImgInput").addEventListener("change", function () { uploadImages(this.files || []); this.value = ""; });

  /* ---------- 插入：音乐 / 视频 / 链接嵌入 / 代码块 ---------- */
  var MEXT = { audio: ["mp3", "m4a", "aac", "ogg", "oga", "wav", "flac"], video: ["mp4", "webm", "mov", "m4v"] };
  var MMAX = { audio: 50, video: 300 };
  var MTYPE = { "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/aac": "aac", "audio/ogg": "ogg",
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav", "audio/flac": "flac", "audio/x-flac": "flac",
    "video/mp4": "mp4", "video/webm": "webm", "video/quicktime": "mov" };
  var CODE_LANGS = [["", "纯文本"], ["js", "JavaScript"], ["py", "Python"], ["sql", "SQL"], ["sh", "Shell"], ["json", "JSON"],
    ["html", "HTML"], ["css", "CSS"], ["java", "Java"], ["go", "Go"], ["cpp", "C / C++"]];
  function extOf(n) { var m = /\.([A-Za-z0-9]{1,5})$/.exec(n || ""); return m ? m[1].toLowerCase() : ""; }
  function kindOf(f) {
    var e = extOf(f.name), t = (f.type || "").toLowerCase();
    if (MEXT.audio.indexOf(e) >= 0) { return "audio"; }
    if (MEXT.video.indexOf(e) >= 0) { return "video"; }
    if (!e && MTYPE[t]) { return /^audio/.test(t) ? "audio" : "video"; }
    return "";
  }
  function mediaFiles(fs) { var out = []; for (var i = 0; i < fs.length; i++) { var k = kindOf(fs[i]); if (k) { out.push([fs[i], k]); } } return out; }
  function nameOf(f) { var n = f.name || "粘贴的文件"; return extOf(n) ? n : n + "." + (MTYPE[(f.type || "").toLowerCase()] || "bin"); }
  function mdTitle(t) { return String(t || "").replace(/[\[\]\r\n]+/g, " ").replace(/\s+/g, " ").replace(/^\s+|\s+$/g, "").slice(0, 80); }
  function hsize(n) { return n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB"; }

  /* 上传队列（编辑器里的上传条）：分块传，显示进度，失败可重试（从服务器已收到的位置续传） */
  var UPS = [], upSeq = 0;
  function upMedia(f, kind) {
    if (!ED) { return; }
    if (f.size > MMAX[kind] * 1048576) { toast("「" + (f.name || "文件") + "」超过 " + MMAX[kind] + "MB，" + (kind === "audio" ? "音频" : "视频") + "单个最多 " + MMAX[kind] + "MB", true); return; }
    if (!f.size) { toast("「" + (f.name || "文件") + "」是空的", true); return; }
    var u = { n: ++upSeq, f: f, kind: kind, name: nameOf(f), uid: "", sent: 0, cur: 0, chunk: 8388608, st: "up", msg: "", ed: ED, owner: ED.id || "" };
    UPS.push(u); renderUps(); upStart(u);
  }
  function upStart(u) {
    u.st = "up"; u.msg = ""; u.fatal = false; renderUps();
    if (!u.uid) {
      api("POST", "/api/jot/media/init", { kind: u.kind, name: u.name, size: u.f.size, owner: u.owner }, function (r, code) {
        if (u.st === "gone") { return; }
        if (!r.ok) { upFail(u, r.msg || "没传上", code === 400 || code === 413); return; }
        u.uid = r.uid; u.chunk = r.chunk || u.chunk; u.sent = 0; upNext(u);
      });
      return;
    }
    api("GET", "/api/jot/media/status?uid=" + encodeURIComponent(u.uid), null, function (r, code) {
      if (u.st === "gone") { return; }
      if (r.ok) { u.sent = r.received; upNext(u); }
      else if (code === 404) { u.uid = ""; upStart(u); }
      else { upFail(u, r.msg || "网络不通"); }
    });
  }
  function upNext(u) {
    var end = Math.min(u.f.size, u.sent + u.chunk), x = new XMLHttpRequest();
    u.x = x;
    x.open("POST", "/api/jot/media/chunk?uid=" + encodeURIComponent(u.uid) + "&offset=" + u.sent);
    x.setRequestHeader("X-WB", "1");
    x.setRequestHeader("Content-Type", "application/octet-stream");
    if (x.upload) { x.upload.onprogress = function (e) { if (e.lengthComputable) { u.cur = e.loaded; renderUps(); } }; }
    x.onload = function () {
      var r = null; try { r = JSON.parse(x.responseText); } catch (e) {}
      u.cur = 0; u.x = null;
      if (u.st === "gone") { return; }
      if (!r || !r.ok) {
        if (r && typeof r.received === "number") { u.sent = r.received; }
        upFail(u, (r && r.msg) || ("服务器返回 " + x.status), x.status === 400 && !(r && typeof r.received === "number"));
        return;
      }
      if (r.done) { upDone(u, r); return; }
      u.sent = r.received; renderUps(); upNext(u);
    };
    x.onerror = function () { u.cur = 0; u.x = null; if (u.st !== "gone") { upFail(u, "网络断了"); } };
    x.send(u.f.slice(u.sent, end));
  }
  function upFail(u, msg, fatal) { u.st = "err"; u.msg = msg; u.fatal = !!fatal; if (fatal) { u.uid = ""; } renderUps(); }
  function upDone(u, r) {
    u.st = "done"; u.sent = u.f.size;
    if (ED && ED === u.ed && $("nbEdMask").classList.contains("open")) {
      insertText(r.markdown); preview(true); u.msg = "已插入";
    } else { u.msg = "传好了，但编辑器已经关了，没插入"; toast("「" + u.name + "」" + u.msg, true); }
    renderUps();
    setTimeout(function () { upRemove(u); }, 5000);
  }
  function upRemove(u) {
    if (u.x) { try { u.x.abort(); } catch (e) {} }
    u.st = u.st === "done" ? "done" : "gone";
    UPS = UPS.filter(function (x) { return x !== u; }); renderUps();
  }
  function renderUps() {
    var box = $("nbUpQ"), mine = UPS.filter(function (u) { return u.ed === ED; });
    if (!mine.length) { box.hidden = true; box.innerHTML = ""; return; }
    var h = "";
    mine.forEach(function (u) {
      var pct = Math.min(100, Math.floor((u.sent + u.cur) * 100 / u.f.size));
      h += '<div class="nb-up ' + u.st + '" data-up="' + u.n + '"><span class="nb-up-i" aria-hidden="true">' + (u.kind === "audio" ? "♪" : "▶") + '</span>' +
        '<span class="nb-up-n"><b>' + esc(u.name) + '</b><small>' + (u.st === "up" ? "上传中 " + pct + "% · " + hsize(u.f.size) : esc(u.msg)) + '</small>' +
        '<progress max="100" value="' + pct + '" aria-label="上传进度">' + pct + '%</progress></span>' +
        (u.st === "err" && !u.fatal ? '<button type="button" class="nb-btn sm" data-upa="retry">重试</button>' : "") +
        (u.st !== "done" ? '<button type="button" class="nb-link" data-upa="x">' + (u.st === "up" ? "取消" : "移除") + '</button>' : "") + '</div>';
    });
    box.innerHTML = h; box.hidden = false;
  }
  $("nbUpQ").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-upa]") : null; if (!b) { return; }
    var n = +b.closest("[data-up]").getAttribute("data-up"), u = null;
    UPS.forEach(function (x) { if (x.n === n) { u = x; } });
    if (!u) { return; }
    if (b.getAttribute("data-upa") === "retry") { upStart(u); } else { upRemove(u); }
  });
  var pickKind = "";
  $("nbMediaInput").addEventListener("change", function () {
    var fs = this.files || [], bad = 0;
    for (var i = 0; i < fs.length; i++) { var k = kindOf(fs[i]); if (k === pickKind) { upMedia(fs[i], k); } else { bad++; } }
    if (bad) { toast(pickKind === "audio" ? "只支持 mp3/m4a/aac/ogg/wav/flac 音频" : "只支持 mp4/webm/mov 视频", true); }
    this.value = "";
  });
  function pickMedia(kind) {
    var inp = $("nbMediaInput");
    pickKind = kind;
    inp.setAttribute("accept", MEXT[kind].map(function (e) { return "." + e; }).join(",") + "," + kind + "/*");
    closeDlg("nbInMask");
    inp.click();
  }

  /* 「＋插入」：桌面下拉菜单，手机底部弹层 */
  var insBtn = $("nbInsBtn"), insM = $("nbInsMenu");
  function insMenuOpen() { return !insM.hidden; }
  function insMenu(on) {
    if (on && isMobile()) { openIns("menu", insBtn); return; }
    insM.hidden = !on; insBtn.setAttribute("aria-expanded", on ? "true" : "false");
    if (on) {
      var r = insBtn.getBoundingClientRect();
      insM.style.top = Math.round(r.bottom + 4) + "px";
      insM.style.left = Math.round(Math.max(8, Math.min(r.left, window.innerWidth - insM.offsetWidth - 8))) + "px";
      var f = insM.querySelector("button"); if (f) { f.focus(); }
    }
  }
  insBtn.addEventListener("click", function (e) { e.stopPropagation(); insMenu(!insMenuOpen()); });
  insM.addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-ins]") : null; if (!b) { return; }
    insMenu(false); openIns(b.getAttribute("data-ins"), insBtn);
  });
  insM.addEventListener("keydown", function (e) {
    var bs = insM.querySelectorAll("button"), i = Array.prototype.indexOf.call(bs, document.activeElement);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); bs[(i + (e.key === "ArrowDown" ? 1 : bs.length - 1)) % bs.length].focus(); }
    if (e.key === "Tab") { insMenu(false); }
  });
  document.addEventListener("click", function (e) { if (insMenuOpen() && !insM.contains(e.target) && e.target !== insBtn) { insMenu(false); } });
  window.addEventListener("resize", function () { if (insMenuOpen()) { insMenu(false); } });

  var IN = { p: "", tab: "lib", sgT: 0, emT: 0, emX: null, em: null, fromMenu: false };
  var IN_TITLE = { menu: "插入", music: "插入音乐", video: "插入视频", embed: "链接嵌入", code: "插入代码块" };
  function openIns(p, from) {
    IN.fromMenu = p === "menu" ? true : (isMobile() && $("nbInMask").classList.contains("open") && IN.p === "menu");
    IN.p = p; IN.em = null;
    renderIns();
    openDlg("nbInMask", from);
    setTimeout(function () { var f = $("nbInBody").querySelector("input:not([type=file]),textarea,button"); try { if (f && !isMobile()) { f.focus(); } } catch (e) {} }, 120);
  }
  function dropZone(kind) {
    return '<button type="button" class="nb-drop" data-pick="' + kind + '"><b>选择' + (kind === "audio" ? "音频" : "视频") + '文件</b>' +
      '<small>也可以直接拖进来，或拖/粘贴到正文里 · ' + (kind === "audio" ? "mp3、m4a、aac、ogg、wav、flac，单个 ≤ 50MB" : "mp4、webm、mov，单个 ≤ 300MB") + '</small></button>' +
      '<p class="nb-tip">上传进度显示在编辑器工具栏下面，失败了可以点「重试」接着传。文件只属于这一篇，删掉这篇会一起删掉。</p>';
  }
  function renderIns() {
    var p = IN.p, b = $("nbInBody"), f = $("nbInFoot"), h = "", ft = "";
    $("nbInTitle").textContent = IN_TITLE[p] || "插入";
    $("nbInMask").firstElementChild.className = "nb-dlg nb-in nb-in-" + p;
    if (p !== "menu" && IN.fromMenu) { h += '<button type="button" class="nb-link nb-in-back" data-in="menu">‹ 插入别的</button>'; }
    if (p === "menu") {
      h += '<div class="nb-in-list">' + insM.innerHTML.replace(/ role="menuitem"/g, "") + '</div>';
    } else if (p === "music") {
      h += '<nav class="seg-tabs nb-in-tabs" aria-label="来源"><a href="#" data-tab="lib"' + (IN.tab === "lib" ? ' class="on"' : "") + '>曲库</a><a href="#" data-tab="up"' + (IN.tab === "up" ? ' class="on"' : "") + '>上传音频</a></nav>';
      if (IN.tab === "lib") {
        h += '<input type="search" id="nbInSgQ" class="nb-search" placeholder="搜歌名或歌手" maxlength="120" aria-label="搜歌名或歌手"><div class="nb-sg-list" id="nbInSgList"></div>' +
          '<p class="nb-tip">点一首插入到光标处。公开页经分享链接代理播放，曲库连不上时这一块自动不显示。一篇可以插多首。</p>';
      } else { h += dropZone("audio"); }
    } else if (p === "video") {
      h += dropZone("video") + '<p class="nb-tip">要放 B 站、YouTube 等外站视频，用「链接嵌入」，不用下载再上传。</p>';
    } else if (p === "embed") {
      h += '<label class="nb-f nb-f-wide"><span>链接</span><input id="nbInUrl" class="nb-search" inputmode="url" maxlength="2000" placeholder="粘贴播放页链接，如 https://www.bilibili.com/video/BV…"></label>' +
        '<label class="nb-f nb-f-wide"><span>标题（可不写）</span><input id="nbInEmT" class="nb-search" maxlength="80"></label>' +
        '<div class="nb-in-em" id="nbInEm" role="status"><span class="nb-tip">支持 B 站、YouTube、腾讯视频、优酷、网易云音乐（单曲）、QQ 音乐（单曲）的完整播放页链接。</span></div>';
      ft = '<span class="nb-grow"></span><button type="button" class="nb-btn" data-close>取消</button><button type="button" class="nb-btn pri" id="nbInEmGo" disabled>插入</button>';
    } else if (p === "code") {
      var last = lsGet("nb_code_lang") || "", opts = "";
      CODE_LANGS.forEach(function (l) { opts += '<option value="' + l[0] + '"' + (l[0] === last ? " selected" : "") + '>' + esc(l[1]) + '</option>'; });
      var sel = body.value.slice(body.selectionStart, body.selectionEnd);
      h += '<label class="nb-f"><span>语言</span><select id="nbInLang" class="nb-sel">' + opts + '</select></label>' +
        '<label class="nb-f nb-f-wide"><span>代码</span><textarea id="nbInCode" class="nb-in-codebox" rows="10" spellcheck="false" placeholder="把代码粘贴到这里">' + esc(sel) + '</textarea></label>' +
        '<p class="nb-tip">预览和公开页里等宽显示、能横向滚动、右上角有「复制」；JS/Python/SQL/Shell/JSON/HTML/CSS 会简单着色。</p>';
      ft = '<span class="nb-grow"></span><button type="button" class="nb-btn" data-close>取消</button><button type="button" class="nb-btn pri" id="nbInCodeGo">插入代码块</button>';
    }
    b.innerHTML = h; f.innerHTML = ft; f.hidden = !ft;
    if (p === "music" && IN.tab === "lib") { insSongs(""); }
  }
  function insSongs(q) {
    var box = $("nbInSgList"); if (!box) { return; }
    box.innerHTML = '<div class="nb-empty wb-sub-pill">正在读曲库…</div>';
    api("GET", "/api/player/songs?query=" + encodeURIComponent(q), null, function (r, code) {
      if (!$("nbInSgList")) { return; }
      if (!r.ok) { box.innerHTML = '<div class="nb-empty wb-sub-pill err">' + esc(code === 503 ? "还没配置音源：系统设置 → Navidrome 音源（也可以切到「上传音频」）" : (r.msg || "曲库暂时连不上")) + '</div>'; return; }
      if (!r.tracks.length) { box.innerHTML = '<div class="nb-empty wb-sub-pill">没找到</div>'; return; }
      var h = "";
      r.tracks.slice(0, 60).forEach(function (t, i) {
        h += '<button type="button" class="nb-sg" data-i="' + i + '"><b>' + esc(t.title) + '</b><small>' + esc([t.artist, t.album].filter(Boolean).join(" · ")) + '</small></button>';
      });
      box.innerHTML = h; box._tracks = r.tracks;
    });
  }
  function embedCheck() {
    var v = ($("nbInUrl") || {}).value || "", box = $("nbInEm"), go = $("nbInEmGo");
    IN.em = null; if (go) { go.disabled = true; }
    if (IN.emX) { try { IN.emX.abort(); } catch (e) {} }
    if (!v.replace(/\s/g, "")) { return; }
    box.innerHTML = '<span class="nb-tip">正在识别…</span>';
    IN.emX = api("POST", "/api/jot/embed", { url: v }, function (r) {
      IN.emX = null;
      if (!$("nbInEm")) { return; }
      if (!r.ok) { box.innerHTML = '<span class="nb-tip warn">' + esc(r.msg || "认不出这个链接") + '</span>'; return; }
      IN.em = r.embed;
      box.innerHTML = '<span class="nb-in-ok">✓ ' + esc(r.embed.name) + (r.embed.audio ? " 单曲" : " 视频") + ' · ' + esc(r.embed.id) + '</span>';
      $("nbInEmGo").disabled = false;
    });
  }
  $("nbInBody").addEventListener("click", function (e) {
    var t = e.target.closest ? e.target.closest("[data-in],[data-ins],[data-tab],[data-pick],.nb-sg") : null; if (!t) { return; }
    if (t.getAttribute("data-in")) { IN.p = t.getAttribute("data-in"); renderIns(); return; }
    if (t.getAttribute("data-ins")) { IN.fromMenu = true; IN.p = t.getAttribute("data-ins"); renderIns(); return; }
    if (t.getAttribute("data-tab")) { e.preventDefault(); IN.tab = t.getAttribute("data-tab"); renderIns(); return; }
    if (t.getAttribute("data-pick")) { pickMedia(t.getAttribute("data-pick")); return; }
    var tr = ($("nbInSgList") && $("nbInSgList")._tracks || [])[+t.getAttribute("data-i")];
    if (tr) {
      if (!/^[A-Za-z0-9_.:-]{1,256}$/.test(String(tr.id || ""))) { toast("这首的编号不能插入", true); return; }
      insertText("::audio[" + (mdTitle([tr.title, tr.artist].filter(Boolean).join(" - ")) || "歌曲") + "](song:" + tr.id + ")");
      closeDlg("nbInMask"); preview(true); toast("已插入：" + tr.title);
    }
  });
  $("nbInBody").addEventListener("input", function (e) {
    if (e.target.id === "nbInSgQ") { var v = e.target.value; clearTimeout(IN.sgT); IN.sgT = setTimeout(function () { insSongs(v); }, 300); }
    if (e.target.id === "nbInUrl") { clearTimeout(IN.emT); IN.emT = setTimeout(embedCheck, 300); }
  });
  $("nbInBody").addEventListener("change", function (e) { if (e.target.id === "nbInLang") { lsSet("nb_code_lang", e.target.value || null); } });
  $("nbInBody").addEventListener("keydown", function (e) {
    if (e.key === "Enter" && e.target.id === "nbInUrl" || e.key === "Enter" && e.target.id === "nbInEmT") { e.preventDefault(); if (IN.em) { $("nbInEmGo").click(); } }
    if (e.key === "Tab" && e.target.id === "nbInCode" && !e.shiftKey) {   /* 代码框里 Tab 插两个空格 */
      e.preventDefault(); var ta = e.target, s = ta.selectionStart; ta.value = ta.value.slice(0, s) + "  " + ta.value.slice(ta.selectionEnd); ta.selectionStart = ta.selectionEnd = s + 2;
    }
  });
  var inDrag = $("nbInMask").firstElementChild;
  inDrag.addEventListener("dragover", function (e) { if (IN.p === "music" || IN.p === "video") { e.preventDefault(); inDrag.classList.add("drag"); } });
  inDrag.addEventListener("dragleave", function () { inDrag.classList.remove("drag"); });
  inDrag.addEventListener("drop", function (e) {
    inDrag.classList.remove("drag");
    if (!(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length)) { return; }
    e.preventDefault();
    var md_ = mediaFiles(e.dataTransfer.files);
    if (!md_.length) { toast("只支持音频（mp3/m4a/aac/ogg/wav/flac）和视频（mp4/webm/mov）", true); return; }
    closeDlg("nbInMask"); md_.forEach(function (x) { upMedia(x[0], x[1]); });
  });
  $("nbInFoot").addEventListener("click", function (e) {
    var t = e.target;
    if (t.id === "nbInEmGo" && IN.em) {
      insertText("::embed[" + mdTitle($("nbInEmT").value) + "](" + IN.em.canon + ")");
      closeDlg("nbInMask"); preview(true); toast("已插入" + IN.em.name);
    } else if (t.id === "nbInCodeGo") {
      var code = $("nbInCode").value.replace(/\s+$/, ""), lang = $("nbInLang").value;
      if (!code) { toast("先把代码粘贴进来", true); return; }
      var run = 2; (code.match(/^ {0,3}`{3,}/mg) || []).forEach(function (m) { run = Math.max(run, m.replace(/ /g, "").length); });
      var fence = new Array(run + 2).join("`");
      insertText(fence + lang + "\n" + code + "\n" + fence);
      closeDlg("nbInMask"); preview(true);
    }
  });

  /* ---------- 配乐 ---------- */
  var sgT = 0, sgItem = null;
  $("nbSongBtn").addEventListener("click", function () { var b = this; needSaved(function (it) { openSong(it, b); }); });
  $("nbEdSong").addEventListener("click", function (e) {
    var t = e.target;
    if (t.id === "nbSongChange") { needSaved(function (it) { openSong(it, t); }); }
    if (t.id === "nbSongDel") { setSong(null); }
  });
  function openSong(it, from) {
    sgItem = it;
    $("nbSgQ").value = "";
    openDlg("nbSgMask", from);
    searchSongs("");
    setTimeout(function () { try { $("nbSgQ").focus(); } catch (e) {} }, 100);
  }
  function searchSongs(q) {
    var box = $("nbSgList");
    box.innerHTML = '<div class="nb-empty wb-sub-pill">正在读曲库…</div>';
    api("GET", "/api/player/songs?query=" + encodeURIComponent(q), null, function (r, code) {
      if (!r.ok) {
        box.innerHTML = '<div class="nb-empty wb-sub-pill err">' + esc(code === 503 ? "还没配置音源：系统设置 → Navidrome 音源" : (r.msg || "曲库暂时连不上")) + '</div>'; return;
      }
      if (!r.tracks.length) { box.innerHTML = '<div class="nb-empty wb-sub-pill">没找到</div>'; return; }
      var h = "";
      r.tracks.slice(0, 60).forEach(function (t, i) {
        h += '<button type="button" class="nb-sg" data-i="' + i + '"><b>' + esc(t.title) + '</b><small>' + esc([t.artist, t.album].filter(Boolean).join(" · ")) + '</small></button>';
      });
      box.innerHTML = h; box._tracks = r.tracks;
    });
  }
  $("nbSgQ").addEventListener("input", function () { var v = this.value; clearTimeout(sgT); sgT = setTimeout(function () { searchSongs(v); }, 300); });
  $("nbSgList").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest(".nb-sg") : null; if (!b) { return; }
    var t = (this._tracks || [])[+b.getAttribute("data-i")]; if (!t) { return; }
    setSong({ id: t.id, title: t.title, artist: t.artist, album: t.album, coverArt: t.coverArt, duration: t.duration });
    closeDlg("nbSgMask");
  });
  $("nbSgNone").addEventListener("click", function () { setSong(null); closeDlg("nbSgMask"); });
  function setSong(s) {
    var id = (ED && ED.id) || (sgItem && sgItem.id); if (!id) { return; }
    api("POST", "/api/jot/song", { id: id, song: s }, function (r) {
      if (!r.ok) { toast(r.msg || "配乐没设上", true); return; }
      if (ED && ED.id === id) { ED.item = r.item; renderSong(r.item.song); }
      toast(s ? "配乐：" + s.title : "已去掉配乐"); refreshRow();
    });
  }

  /* ---------- 公开分享 ---------- */
  var ST = null;
  function openShare(it, from) { ST = it; renderShare(); openDlg("nbShMask", from); }
  function shareUrl(it) { return it.share && it.share.url ? absUrl(it.share.url) : ""; }
  function renderShare() {
    var it = ST, b = $("nbShBody"), h = "", isWork = it.cat === "work";
    var tip = '<p class="nb-tip">直接把链接粘贴到微信聊天，只会显示成一行文字链接；用微信扫这个二维码打开，再点右上角「…」转发给朋友，卡片会带封面和摘要。</p>';
    if (!it.share || !it.share.on) {
      h += '<p>生成一个不用登录就能看的只读网页（手机、微信里都能打开）。链接带随机码，随时可以关掉，关掉后旧链接立即失效。</p>';
      if (isWork) { h += '<label class="nb-check warn"><input type="checkbox" id="nbShConfirm"> <span>这是<b>工作记录</b>，默认不公开。我确认要公开这一条。</span></label>'; }
      h += '<div class="nb-row"><button type="button" class="nb-btn pri" id="nbShOn"' + (isWork ? " disabled" : "") + '>生成公开链接</button></div>';
    } else {
      var url = shareUrl(it);
      h += '<div class="nb-url"><input readonly id="nbShUrl" value="' + esc(url) + '" aria-label="公开链接"><button type="button" class="nb-btn pri" id="nbShCopy">复制链接</button></div>';
      h += '<div class="nb-sh-grid"><div class="nb-qr" id="nbShQr" aria-label="二维码"></div><div class="nb-sh-side">' +
        '<p class="nb-sh-views">已被打开 <b>' + (it.share.views || 0) + '</b> 次' + (it.share.last ? "，最近 " + esc(ftime(it.share.last)) : "") + '</p>' +
        (navigator.share ? '<button type="button" class="nb-btn" id="nbShSys">系统分享…</button>' : "") +
        '<a class="nb-btn" href="' + esc(url) + '" target="_blank" rel="noopener">打开看看</a>' +
        '<button type="button" class="nb-btn" id="nbShRegen">重新生成</button>' +
        '<button type="button" class="nb-btn danger" id="nbShOff">关闭链接</button></div></div>' + tip;
      if (/^http:\/\/(127\.|localhost)/.test(url)) { h += '<p class="nb-tip warn">现在是本机地址，别人打不开。在「Agent → 接入」里填好正式地址后再分享。</p>'; }
    }
    /* 封面 */
    var imgs = it.images || [];
    h += '<div class="nb-cover"><div class="nb-cover-h">分享封面 <small>（微信/QQ 卡片用，建议 ≥300×300）</small></div><div class="nb-cover-list">';
    h += '<button type="button" class="nb-cv' + (!it.cover ? " on" : "") + '" data-img=""><span class="nb-cv-auto">自动</span><small>' + (it.cover_auto ? "第一张图" : "默认封面") + '</small></button>';
    imgs.forEach(function (id) { h += '<button type="button" class="nb-cv' + (it.cover === id ? " on" : "") + '" data-img="' + esc(id) + '"><img src="/api/jot/img?id=' + esc(id) + '" alt="候选封面"></button>'; });
    h += '</div>' + (imgs.length ? "" : '<p class="nb-tip">这篇没有图片，分享时用默认封面。</p>') + '</div>';
    if (it.song) { h += '<p class="nb-tip">♪ 公开页会带配乐「' + esc(it.song.title) + '」，访客点一下播放（曲库连不上时自动不显示播放器）。只分享你有权公开的音乐。</p>'; }
    b.innerHTML = h;
    var qr = $("nbShQr");
    if (qr) {
      if (window.qrcode) {
        try { var q = window.qrcode(0, "M"); q.addData(shareUrl(it)); q.make(); qr.innerHTML = q.createSvgTag(4, 8); }
        catch (e) { qr.textContent = "二维码生成失败"; }
      } else { qr.textContent = "二维码组件没加载到"; }
    }
  }
  $("nbShBody").addEventListener("change", function (e) { if (e.target.id === "nbShConfirm") { $("nbShOn").disabled = !e.target.checked; } });
  $("nbShBody").addEventListener("click", function (e) {
    var t = e.target.closest ? e.target.closest("button,a") : null; if (!t || !ST) { return; }
    if (t.id === "nbShOn") { shareCall({ id: ST.id, on: true, confirm_work: !!($("nbShConfirm") && $("nbShConfirm").checked) }, "公开链接已生成"); }
    else if (t.id === "nbShCopy") { copy($("nbShUrl").value); }
    else if (t.id === "nbShSys") {
      navigator.share({ title: ST.title || "随手记", text: ST.title || "", url: shareUrl(ST) }).catch(function () {});
    } else if (t.id === "nbShRegen") {
      confirmDlg("重新生成链接", "重新生成后，<b>旧链接立即失效</b>，已经发出去的要重新发。", "重新生成", function () { shareCall({ id: ST.id, on: true, regen: true, confirm_work: ST.cat === "work" }, "已换成新链接"); }, t);
    } else if (t.id === "nbShOff") {
      confirmDlg("关闭公开链接", "关闭后，别人再打开这个链接会看到「已失效」。", "关闭链接", function () { shareCall({ id: ST.id, on: false }, "链接已关闭"); }, t);
    } else if (t.classList.contains("nb-cv")) {
      api("POST", "/api/jot/cover", { id: ST.id, img: t.getAttribute("data-img") }, function (r) {
        if (!r.ok) { toast(r.msg || "封面没设上", true); return; }
        ST = r.item; renderShare(); toast("封面已设好");
      });
    }
  });
  function shareCall(p, okMsg) {
    api("POST", "/api/jot/share", p, function (r) {
      if (!r.ok) { toast(r.msg || "没成功", true); return; }
      ST = r.item; renderShare(); toast(okMsg);
      if (ED && ED.id === ST.id) { ED.item = ST; renderEdFoot(ST); }
      refreshRow();
    });
  }
  function copy(t) {
    function fallback() {
      var i = $("nbShUrl"); if (i) { i.focus(); i.select(); }
      try { document.execCommand("copy"); toast("已复制"); } catch (e) { toast("复制不了，长按链接手动复制", true); }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) { navigator.clipboard.writeText(t).then(function () { toast("已复制，发到微信里是一行文字链接"); }, fallback); }
    else { fallback(); }
  }

  /* ---------- 版本 ---------- */
  var VT = null;
  function openVersions(it, from) { VT = it; renderVersions(); openDlg("nbVsMask", from); }
  function renderVersions() {
    var it = VT, vs = (it.versions || []).slice().reverse(), h = "";
    $("nbVsTitle").textContent = "版本 · " + (it.title || "这篇");
    if (!vs.length) { h = '<div class="nb-empty wb-sub-pill">还没有版本。交给 Agent 润色、扩写后，它写回的新版本会出现在这里，原文不会被改。</div>'; }
    vs.forEach(function (v) {
      h += '<div class="nb-v" data-vid="' + esc(v.vid) + '"><div class="nb-v-i"><b>' + esc(v.by_name || (v.by === "user" ? "原文" : "Agent")) + '</b>' +
        '<small>' + esc(ftime(v.at)) + ' · ' + v.chars + ' 字' + (v.title ? " · 标题「" + esc(v.title) + "」" : "") + (v.tags ? " · " + v.tags.map(function (t) { return "#" + esc(t); }).join(" ") : "") + '</small>' +
        (v.note ? '<p>' + esc(v.note) + '</p>' : "") + '</div><div class="nb-v-a">' +
        '<button type="button" class="nb-btn sm" data-v="diff">对比</button><button type="button" class="nb-btn sm pri" data-v="adopt">采用</button>' +
        '<button type="button" class="nb-btn sm danger" data-v="del">删除</button></div></div>';
    });
    $("nbVsBody").innerHTML = h;
  }
  function parts(ps) { return ps.map(function (p) { return p[0] ? "<mark>" + esc(p[1]) + "</mark>" : esc(p[1]); }).join(""); }
  function showDiff(vid) {
    var box = $("nbVsBody");
    box.innerHTML = '<div class="nb-empty wb-sub-pill">正在对比…</div>';
    api("GET", "/api/jot/diff?id=" + encodeURIComponent(VT.id) + "&vid=" + encodeURIComponent(vid), null, function (r) {
      if (!r.ok) { box.innerHTML = '<div class="nb-empty wb-sub-pill err">' + esc(r.msg) + '</div>'; return; }
      var h = '<div class="nb-diff-h"><button type="button" class="nb-link" data-v="back">‹ 返回版本列表</button><span class="nb-grow"></span>' +
        '<span class="nb-legend"><i class="d"></i>原文 <i class="a"></i>' + esc(r.version.by_name || "新版本") + '</span></div>';
      if (r.title) { h += '<div class="nb-diff-meta">标题：<del>' + esc(r.title.old || "（无）") + '</del> → <ins>' + esc(r.title.new) + '</ins></div>'; }
      if (r.tags) { h += '<div class="nb-diff-meta">标签：<del>' + esc(r.tags.old.join(" ") || "（无）") + '</del> → <ins>' + esc(r.tags.new.join(" ")) + '</ins></div>'; }
      h += '<div class="nb-diff" role="table" aria-label="对比">';
      var same = 0;
      r.lines.forEach(function (l) {
        if (l.t === "same") { same++; h += '<div class="nb-dl s"><span>' + (esc(l.s) || "&nbsp;") + '</span></div>'; return; }
        h += '<div class="nb-dl ' + (l.t === "add" ? "a" : "d") + '"><b>' + (l.t === "add" ? "+" : "−") + '</b><span>' + (l.parts ? parts(l.parts) : (esc(l.s) || "&nbsp;")) + '</span></div>';
      });
      if (same === r.lines.length) { h += '<div class="nb-empty wb-sub-pill">正文完全一样</div>'; }
      h += '</div><div class="nb-row end"><button type="button" class="nb-btn danger" data-v="del" data-vid="' + esc(vid) + '">删除这个版本</button>' +
        '<button type="button" class="nb-btn pri" data-v="adopt" data-vid="' + esc(vid) + '">采用这个版本</button></div>';
      box.innerHTML = h;
    });
  }
  $("nbVsBody").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-v]") : null; if (!b || !VT) { return; }
    var act = b.getAttribute("data-v"), row = b.closest(".nb-v"), vid = b.getAttribute("data-vid") || (row && row.getAttribute("data-vid"));
    if (act === "back") { renderVersions(); return; }
    if (act === "diff") { showDiff(vid); return; }
    if (act === "del") {
      confirmDlg("删除版本", "删除这个版本？原文不受影响。", "删除", function () {
        api("POST", "/api/jot/version/delete", { id: VT.id, vid: vid }, function (r) {
          if (!r.ok) { toast(r.msg || "没删掉", true); return; }
          VT = r.item; renderVersions(); afterVersion(r.item); toast("版本已删除");
        });
      }, b);
      return;
    }
    if (act === "adopt") {
      var go = function () {
        api("POST", "/api/jot/version/adopt", { id: VT.id, vid: vid, rev: VT.rev }, function (r) {
          if (!r.ok) { toast(r.msg || "没采用上", true); if (r.item) { VT = r.item; renderVersions(); } return; }
          VT = r.item; renderVersions(); afterVersion(r.item, true); toast("已采用；原来的正文存成了一个版本，可以再换回来");
        });
      };
      if (ED && ED.id === VT.id && (ED.dirty || ED.saving)) {
        save(function (ok) { if (!ok) { toast("编辑器里还有没保存的改动，先处理一下", true); return; } VT.rev = ED.rev; go(); });
      } else { go(); }
    }
  });
  function afterVersion(it, reload) {
    if (ED && ED.id === it.id) {
      ED.item = it; ED.rev = it.rev;
      if (reload) { fill(it); ED.last = snapshot(); ED.dirty = false; preview(true); setSt("已采用新版本 " + hm(), "ok"); }
      renderEdFoot(it);
    }
    refreshRow();
  }

  /* ---------- 实时更新（2026-12-02）：别处（Agent、联动、撤销、另一台设备 / 标签页）改了随手记 ---------- */
  // 列表：按现在已加载的条数、现在的筛选安静重读，保住滚动位置，不闪「加载中」。
  function reloadQuiet() {
    var gen = ++listGen, n = Math.min(200, Math.max(50, S.items.length)), y = window.pageYOffset || 0;
    api("GET", "/api/jot/list?" + qs().replace(/^limit=50&offset=\d+/, "limit=" + n + "&offset=0"), null, function (r) {
      if (gen !== listGen || !r.ok) { return; }
      S.items = r.items; S.total = r.total; S.offset = S.items.length;
      applyCats(r.cats);
      renderCounts(r); renderTags(r.tags); renderMonths(r.months); renderWrf(r.wr); renderList();
      if ((window.pageYOffset || 0) !== y) { window.scrollTo(0, y); }
    });
  }
  // 编辑器：开着的这篇被别处改过（版本号变了）绝不覆盖，只出提示条，用户自己选「载入最新」；
  // 选「先不管」就照旧，等保存时走原来的版本冲突（「用我这份覆盖 / 载入那边的」）。
  function checkEditor(changes) {
    if (!ED || !ED.id || !$("nbEdMask").classList.contains("open")) { return; }
    var mine = ED, id = ED.id, hit = false;
    changes.forEach(function (c) { if (c.type === "all" || !c.id || c.id === id) { hit = true; } });
    if (!hit) { return; }
    api("GET", "/api/jot/get?id=" + encodeURIComponent(id), null, function (r, code) {
      if (mine !== ED || mine.saving) { return; }
      var who = WBC.byText(changes), by = who ? "被" + who : "在别的页面或设备上";
      if (!r.ok) {
        if (code === 404) {
          banner("这篇刚" + esc(by) + "删掉了。你这边的内容还在编辑器里，要留着就复制出去。");
        }
        return;
      }
      var it = r.item;
      if (!it || it.rev === mine.rev) { return; }
      mine.stale = it.rev; clearTimeout(mine.timer);   // 先不自动保存（自动保存会撞版本冲突）：等用户选「载入最新」，或自己保存时再走原来的冲突处理
      if (mine.dirty) { setSt("未保存（这篇在别处改过，保存时再选）", "warn"); }
      banner("这篇刚" + esc(by) + "改过（" + esc(hm(it.updated)) + "）。" + (mine.dirty ? "你这边还有没保存的改动，" : "") +
        '<button type="button" class="nb-link" id="nbLiveLoad">载入最新' + (mine.dirty ? "（放弃我这边的改动）" : "") + '</button> ' +
        '<button type="button" class="nb-link" id="nbLiveKeep">先不管</button>');
      $("nbLiveLoad").onclick = function () {
        if (mine !== ED) { return; }
        clearTimeout(ED.timer);
        ED.item = it; ED.rev = it.rev; ED.stale = 0; fill(it); ED.last = snapshot(); ED.dirty = false; lsSet(LSD + ED.id, null);
        $("nbEdBanner").hidden = true; setSt("已载入最新 " + hm(), "ok"); renderEdFoot(it); preview(true);
      };
      $("nbLiveKeep").onclick = function () { $("nbEdBanner").hidden = true; };   // 照旧编辑；点「完成」/ Ctrl+S 保存时走原来的版本冲突（用我这份覆盖 / 载入那边的）
    });
  }
  WBC.onData(["note", "record"], function (changes) { reloadQuiet(); checkEditor(changes); });

  /* ---------- 启动 ---------- */
  autoGrow(quick);
  if (quick.value) { $("nbQuickMsg").textContent = "上次没保存的草稿"; }
  api("GET", "/api/jot/status", null, function (r) { if (r.ok) { S.status = r; TPL = r.templates; } });
  loadTags();
  load();
  window.addEventListener("beforeunload", function (e) {
    if (ED && (ED.dirty || ED.saving)) { e.preventDefault(); e.returnValue = ""; }
  });
})();
