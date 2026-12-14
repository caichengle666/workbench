/* 邮箱页面（ES5 + WBC 公共库）：统一收件箱（账号 / 未读 chip、搜索、加载更多）、阅读弹窗（沙箱 iframe、远程图默认拦截、
 * 附件下载、交给 Agent）、账号管理（添加 / 编辑 / 测试连接 / 立即同步 / 删除 / 用 Google 登录）、设置（含 Google OAuth 客户端）。
 * 用 Google 登录：点击时先同步开一个空弹窗（不被拦），再拿授权地址塞进去；被拦了就当前页跳转，回调后跳回账号页。
 * 回调页用 postMessage（只认同源）+ BroadcastChannel 通知本页刷新账号。
 * Google 登录配置向导（2026-12-02）：五步弹窗（新建项目 → 品牌 → 受众群体 → 客户端 → 填 ID 和密钥），要填的值按当前访问地址
 * 由服务端算好（/api/mail/accounts 的 google.wizard），每个都能一键复制；「检查配置」调 POST /api/mail/oauth/check 逐项给结论。
 * 回信（2026-12-02）：先草稿、后确认发送。读信弹窗「回复」（预填收件人 / Re: 主题 / 引用）和「让 Agent 起草」（交给 Agent，
 * 它只能调 mail.draft_save 存草稿）；「草稿」chip 列出草稿（标出 Agent 起草的）；草稿编辑弹窗 保存 / 发送 / 删除；
 * 发送先 POST /api/mail/draft/prepare 拿确认信息，弹确认框列发件账号、收件人、主题，点「确认发送」才 POST /api/mail/draft/send。
 * 附件和转发（2026-12-02 第二版）：读信弹窗「转发」（GET /api/mail/draft/seed?forward=）；草稿编辑弹窗的附件区：「添加附件」
 * 选文件（手机能选相册 / 文件）逐个 XHR 流式上传到 /api/mail/att/upload（带进度，超过单个上限直接提示不传），
 * 「从快传选」单独 3D 弹窗，回复 / 转发时勾选要带的原信附件（转发默认全选）；加附件前先自动存草稿。确认框列附件名和合计大小。
 * 按邮箱类型分组（2026-12-02）：服务商由后端识别（账号字段 provider，接口给 providers 表：显示名、短名、一个字的徽标、品牌色），
 * 前端不猜。收件箱两排 chip：第一排服务商（全部 / Gmail / QQ …，只有两种及以上服务商才显示），第二排账号（选了服务商只列它的账号、
 * 只有一个账号时不显示；「全部」时列全部账号并按服务商分组）；账号 chip = 服务商徽标 + 账号色点 + 去掉同服务商域名后缀的名字，
 * title 是完整地址。选择记在 localStorage.wbm_filter（{p: 服务商, a: 账号, t: 收件地址}）。列表行、读信弹窗、账号卡片、草稿、确认框都带同样的徽标。
 * cloud-mail「所有地址」（2026-12-03）：账号开了 cm_all 时，收件箱选中这个账号（或只有它的 cloud-mail 分组）后多一级「收件地址」chip
 * （账号那一级为空时就用它的位置，否则在下面多一排 #wbmTChips），按 /api/mail/list?to= 筛；列表行和读信弹窗标出收件地址；
 * 后端降级（不是管理员）的提示 cm_scope.note 显示在提示条和账号卡片上。
 * 删除（2026-12-03）：读信弹窗「删除」。IMAP 账号 = 移到邮件服务器的垃圾箱（POST /api/mail/trash，不用确认），成功后底部出
 * 「已移到「垃圾箱」[撤销]」提示条（#wbmUndo，UNDO_MS 内可点，POST /api/mail/untrash 移回收件箱）；cloud-mail 没有垃圾箱、
 * 是永久删除：先弹 3D 确认窗（#wbmCfMask，说明删了找不回），确认后带 confirm: true，不出撤销条。按钮状态看 /api/mail/get 的 msg.trash。
 * 弹窗用全站 3D 动画 WBPop（没有就直接显隐）；不跳页，分段切换用 history.replaceState。 */
(function () {
  var app = document.getElementById("wbmApp");
  if (!app || app.getAttribute("data-ready")) { return; }
  app.setAttribute("data-ready", "1");

  var S = { tab: app.getAttribute("data-tab") || "inbox", focus: app.getAttribute("data-focus") || "", accounts: [],
    presets: [], intervals: [5], fastChoices: [15, 30, 60], palette: [], settings: {}, items: [], more: false, acct: "", unread: false, q: "",
    loading: false, cur: null, editing: null, pollT: 0, listT: 0, limit: 20, google: {}, gmailWay: "",
    box: /[?&]box=drafts(&|$)/.test(location.search) ? "drafts" : "", drafts: [], dcounts: {}, draft: null, dirty: false,
    dfocus: (/[?&]draft=(d[0-9a-f]{12})(&|$)/.exec(location.search) || [])[1] || "",
    att: { one_max: 18874368, enc_max: 26214400, n_max: 20, raw_cap: 19000000, files_on: false }, ups: [],
    prov: "", providers: [], to: "" };
  (function () {   // 记住的筛选（服务商 / 账号）；账号、服务商不在了由 load() 清掉
    try {
      var f = JSON.parse(localStorage.getItem("wbm_filter") || "{}") || {};
      if (typeof f.p === "string" && /^[a-z_]{1,20}$/.test(f.p)) { S.prov = f.p; }
      if (typeof f.a === "string" && /^a[0-9a-f]{8}$/.test(f.a)) { S.acct = f.a; }
      if (typeof f.t === "string" && /^[^\s@<>"',;]{1,128}@[^\s@<>"',;]{1,253}$/.test(f.t)) { S.to = f.t.toLowerCase(); }
    } catch (e) {}
  })();
  function saveFilter() { try { localStorage.setItem("wbm_filter", JSON.stringify({ p: S.prov, a: S.acct, t: S.to })); } catch (e) {} }
  var ICO = {
    att: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 11.5 12 20a5 5 0 0 1-7-7l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7L9.7 17.7a1.7 1.7 0 0 1-2.4-2.4L15 7.6"/></svg>',
    sync: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12a8 8 0 0 1-14.3 4.9M4 12A8 8 0 0 1 18.3 7.1"/><path d="M18.5 3v4.3h-4.3M5.5 21v-4.3h4.3"/></svg>',
    dl: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg>',
    g: '<svg viewBox="0 0 24 24" aria-hidden="true" class="wbm-g"><path fill="#4285F4" stroke="none" d="M21.6 12.2c0-.7-.1-1.4-.2-2H12v3.8h5.4a4.6 4.6 0 0 1-2 3v2.5h3.2c1.9-1.7 3-4.3 3-7.3z"/><path fill="#34A853" stroke="none" d="M12 22c2.7 0 5-.9 6.6-2.5l-3.2-2.5c-.9.6-2 1-3.4 1-2.6 0-4.8-1.8-5.6-4.1H3.1v2.6A10 10 0 0 0 12 22z"/><path fill="#FBBC05" stroke="none" d="M6.4 13.9a6 6 0 0 1 0-3.8V7.5H3.1a10 10 0 0 0 0 9z"/><path fill="#EA4335" stroke="none" d="M12 6c1.5 0 2.8.5 3.8 1.5l2.9-2.9A10 10 0 0 0 3.1 7.5l3.3 2.6C7.2 7.8 9.4 6 12 6z"/></svg>'
  };

  function $(id) { return document.getElementById(id); }
  var esc = WBC.esc, two = WBC.two;
  function toast(t, err) { WBC.toast(t, { id: "wbmToast", cls: "wbm-toast", ms: 3000, err: err }); }
  function api(method, url, body) { return WBC.api(method, url, body, { soft: true }); }
  function human(n) {
    n = +n || 0;
    if (n < 1024) { return n + " B"; }
    var u = ["KB", "MB", "GB"], i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
    return n.toFixed(n < 10 ? 1 : 0) + " " + u[i];
  }
  function when(ts) {
    if (!ts) { return ""; }
    var d = new Date(ts * 1000), n = new Date(), diff = (n - d) / 1000;
    if (diff >= 0 && diff < 90) { return "刚刚"; }
    if (diff >= 0 && diff < 3600) { return Math.floor(diff / 60) + " 分钟前"; }
    if (d.toDateString() === n.toDateString()) { return WBC.hm(d); }
    var y = new Date(n.getTime() - 86400000);
    if (d.toDateString() === y.toDateString()) { return "昨天 " + WBC.hm(d); }
    if (d.getFullYear() === n.getFullYear()) { return two(d.getMonth() + 1) + "-" + two(d.getDate()); }
    return WBC.ymd(d);
  }
  function fullTime(ts) { var d = new Date(ts * 1000); return WBC.ymd(d) + " " + WBC.hm(d); }
  function acctOf(id) { for (var i = 0; i < S.accounts.length; i++) { if (S.accounts[i].id === id) { return S.accounts[i]; } } return null; }
  function presetOf(id) { for (var i = 0; i < S.presets.length; i++) { if (S.presets[i].id === id) { return S.presets[i]; } } return null; }
  function color(c) { return /^#[0-9a-fA-F]{6}$/.test(c || "") ? c : "#94a3b8"; }
  /* 服务商：表来自后端（providers），这里只查表、画徽标 */
  var PV_OTHER = { id: "other", label: "其他邮箱", short: "其他", mark: "@", color: "#556173" };
  function provOf(id) {
    for (var i = 0; i < S.providers.length; i++) { if (S.providers[i].id === id) { return S.providers[i]; } }
    return PV_OTHER;
  }
  function provIdx(id) {
    for (var i = 0; i < S.providers.length; i++) { if (S.providers[i].id === id) { return i; } }
    return S.providers.length;
  }
  function pvMark(id, cls) {
    if (!id) { return ""; }
    var p = provOf(id);
    return '<span class="wbm-pv' + (cls ? " " + cls : "") + '" style="background:' + color(p.color) + '" role="img" title="' +
      WBC.escAttr(p.label) + '" aria-label="' + WBC.escAttr(p.label) + '">' + esc(p.mark) + "</span>";
  }
  function acctPv(id) { var a = acctOf(id); return a ? a.provider : ""; }
  function shortName(a) { return a.name_short || a.name || ""; }
  /* 有账号的服务商（按表里的顺序） */
  function provsInUse() {
    var out = [];
    S.accounts.forEach(function (a) { if (a.provider && out.indexOf(a.provider) < 0) { out.push(a.provider); } });
    return out.sort(function (x, y) { return provIdx(x) - provIdx(y); });
  }
  /* 账号按服务商分组（组内保持原来的顺序） */
  function acctsGrouped(list) {
    return list.map(function (a, i) { return { a: a, i: i }; }).sort(function (x, y) {
      return (provIdx(x.a.provider) - provIdx(y.a.provider)) || (x.i - y.i);
    }).map(function (x) { return x.a; });
  }
  /* ---------- 弹窗（3D） ---------- */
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
    var done = function () {
      if (maskId === "wbmRdMask") { $("wbmRdBody").innerHTML = ""; S.cur = null; syncUrl(); }
      if (maskId === "wbmDfMask") { S.draft = null; S.dirty = false; syncUrl(); }
    };
    if (window.WBPop) { window.WBPop.close(m, m.firstElementChild, m._from); setTimeout(done, 450); } else { m.classList.remove("open"); done(); }
    try { if (m._back && m._back.focus) { m._back.focus(); } } catch (e) {}
  }
  ["wbmRdMask", "wbmAcMask", "wbmCfMask", "wbmStMask", "wbmWzMask", "wbmDfMask", "wbmSdMask", "wbmFpMask"].forEach(function (id) {
    var m = $(id);
    m.addEventListener("click", function (e) {
      if (e.target === m || (e.target.closest && e.target.closest("[data-close]"))) { closeDlg(id); }
    });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" && e.keyCode !== 27) { return; }
    ["wbmCfMask", "wbmFpMask", "wbmSdMask", "wbmDfMask", "wbmWzMask", "wbmAcMask", "wbmStMask", "wbmRdMask"].some(function (id) {
      if ($(id).classList.contains("open")) { closeDlg(id); return true; } return false;
    });
  });

  /* ---------- 分段（不跳页） ---------- */
  function syncUrl() {
    try {
      var u = "/?mode=mail" + (S.tab === "accounts" ? "&view=accounts" : "") + (S.box === "drafts" && S.tab !== "accounts" ? "&box=drafts" : "") +
        (S.cur ? "&id=" + S.cur.id : "") + (S.draft && S.draft.id ? "&draft=" + S.draft.id : "");
      var fr = /(^|[?&])_wb_player_frame=1/.test(location.search) ? "&_wb_player_frame=1" : "";
      history.replaceState(null, "", u + fr);
    } catch (e) {}
  }
  function setTab(t) {
    S.tab = t;
    app.setAttribute("data-tab", t);
    $("wbmInbox").hidden = t !== "inbox";
    $("wbmAccts").hidden = t !== "accounts";
    var as = $("wbmTabs").querySelectorAll("a");
    for (var i = 0; i < as.length; i++) {
      var on = as[i].getAttribute("data-tab") === t;
      as[i].className = on ? "on" : "";
      if (on) { as[i].setAttribute("aria-current", "page"); } else { as[i].removeAttribute("aria-current"); }
    }
    syncUrl();
    if (t === "accounts") { renderAccounts(); }
  }
  $("wbmTabs").addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[data-tab]") : null;
    if (!a) { return; }
    e.preventDefault();
    setTab(a.getAttribute("data-tab"));
  });

  /* ---------- 账号状态提示 ---------- */
  function guideFor(a) {
    if (a.auth === "oauth") {
      if (a.token === "reauth") {
        return "常见原因：在 Google 账号里撤销了授权、改了 Google 密码，或 OAuth 客户端还停在「测试」状态（令牌 7 天就失效，要在 Google Cloud 改成「正式版」）。点「重新登录」再授权一次即可，缓存的邮件不会丢。";
      }
      return "Google 登录的账号：服务器要能访问 oauth2.googleapis.com 和 imap.gmail.com:993；客户端 ID / 密钥在邮箱「设置」里。";
    }
    var p = presetOf(a.preset) || {};
    return p.help || "";
  }
  function errText(s) {
    var e = s.error || "", l = s.error_label || "";
    return l && e.indexOf(l) !== 0 ? l + "：" + e : e;
  }
  function statusText(a) {
    var s = a.status || {};
    if (!a.enabled) { return "已停用"; }
    if (s.running) { return "同步中…"; }
    if (a.token === "reauth") { return "需要重新登录：" + (s.error || "Google 登录已失效"); }
    if (s.error) { return errText(s); }
    if (!a.has_secret) { return a.auth === "oauth" ? "还没用 Google 登录" : "还没填密码"; }
    if (s.last_ok) { return "上次同步 " + when(s.last_ok) + (s.partial ? "（还在回填旧邮件）" : "") + rtText(a); }
    return "等待第一次同步";
  }
  function rtText(a) {
    var r = a.realtime || {};
    if (r.state === "live") { return " · 实时推送已连接"; }
    if (r.state === "fallback") { return " · 轮询兜底" + (r.note ? "（" + r.note + "）" : ""); }
    if (r.state === "connecting") { return " · 实时连接中"; }
    return "";
  }
  function renderAlerts() {
    var h = "";
    S.accounts.forEach(function (a) {
      var s = a.status || {};
      if (!a.enabled || !s.error) { return; }
      h += '<div class="wbm-alert" data-id="' + esc(a.id) + '"><i class="wbm-dot" style="background:' + color(a.color) + '"></i>' +
        '<div class="wbm-alert-t">' + pvMark(a.provider) + '<b>' + esc(a.name) + '</b> ' + esc(errText(s) || "同步出错") +
        (a.token === "reauth" ? '<br><small>已暂停自动同步，点「重新登录」用 Google 再登一次</small>' :
          s.paused ? '<br><small>已暂停自动同步，改好密码后点「重试」</small>' : "") + '</div>' +
        (a.auth === "oauth" ? '<button type="button" class="wbm-btn sm pri" data-act="relogin">重新登录</button>' :
          '<button type="button" class="wbm-btn sm" data-act="edit">修改</button>') +
        '<button type="button" class="wbm-btn sm" data-act="sync">重试</button></div>';
    });
    S.accounts.forEach(function (a) {
      var n = a.enabled && !(a.status || {}).error && a.cm_scope && a.cm_scope.note;
      if (!n) { return; }
      h += '<div class="wbm-alert info" data-id="' + WBC.escAttr(a.id) + '"><i class="wbm-dot" style="background:' + color(a.color) + '"></i>' +
        '<div class="wbm-alert-t">' + pvMark(a.provider) + '<b>' + esc(a.name) + '</b> ' + esc(n) + '</div>' +
        '<button type="button" class="wbm-btn sm" data-act="edit">修改</button></div>';
    });
    $("wbmAlerts").innerHTML = h;
  }
  $("wbmAlerts").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("button[data-act]") : null;
    if (!b) { return; }
    var id = b.parentNode.getAttribute("data-id"), act = b.getAttribute("data-act");
    if (act === "edit") { editAccount(acctOf(id), b); } else if (act === "relogin") { googleLogin(id, b); } else { syncNow(id, b); }
  });

  /* ---------- 收件箱 ---------- */
  function chipErr(list) {
    return list.some(function (a) { return a.status && a.status.error && a.enabled; }) ? '<b class="wbm-chip-err" title="同步出错">!</b>' : "";
  }
  function acctChip(a) {
    var u = (a.count || {}).unread || 0, on = S.acct === a.id, p = provOf(a.provider);
    return '<button type="button" class="chip wbm-achip' + (on ? " on" : "") + '" data-acct="' + esc(a.id) + '" aria-pressed="' + (on ? "true" : "false") +
      '" title="' + WBC.escAttr((a.user || a.name || "") + (a.provider ? " · " + p.label : "")) + '">' + pvMark(a.provider) +
      '<span class="wbm-dot" style="background:' + color(a.color) + '"></span><span class="wbm-cn">' + esc(shortName(a)) + "</span>" +
      (u ? "<i>" + u + "</i>" : "") + chipErr([a]) + "</button>";
  }
  /* cloud-mail「所有地址」：当前筛选落在哪个开了 cm_all 的 cloud-mail 账号上（选中它，或选中的分组里只有它，或总共只有它） */
  function cmFocus() {
    var a = S.acct ? acctOf(S.acct) : null;
    if (!a && S.prov) { var l = S.accounts.filter(function (x) { return x.provider === S.prov; }); a = l.length === 1 ? l[0] : null; }
    if (!a && S.accounts.length === 1) { a = S.accounts[0]; }
    return a && a.kind === "cloudmail" && a.cm_all && (a.cm_addrs || []).length ? a : null;
  }
  function addrChips(a) {
    var on0 = !S.to, own = (a.cm_scope && a.cm_scope.own) || [], n0 = 0, doms = {};
    a.cm_addrs.forEach(function (x) { n0 += x.unread || 0; doms[x.addr.split("@")[1]] = 1; });
    var one = Object.keys(doms).length === 1;
    var h = '<button type="button" class="chip wbm-tchip' + (on0 ? " on" : "") + '" data-to="" aria-pressed="' + (on0 ? "true" : "false") +
      '" title="' + WBC.escAttr(a.name + " · 全部 " + a.cm_addrs.length + " 个收件地址") + '"><span class="wbm-cn">全部地址</span>' + (n0 ? "<i>" + n0 + "</i>" : "") + "</button>";
    a.cm_addrs.forEach(function (x) {
      var on = S.to === x.addr, mine = own.indexOf(x.addr) >= 0;
      h += '<button type="button" class="chip wbm-tchip' + (on ? " on" : "") + '" data-to="' + WBC.escAttr(x.addr) + '" aria-pressed="' + (on ? "true" : "false") +
        '" title="' + WBC.escAttr(x.addr + " · " + x.n + " 封" + (mine ? " · 登录用户名下，可以用它回信" : "")) + '"><span class="wbm-at">@</span><span class="wbm-cn">' +
        esc(one ? x.addr.split("@")[0] : x.addr) + "</span>" + (x.unread ? "<i>" + x.unread + "</i>" : "") + "</button>";
    });
    return h;
  }
  function renderChips() {
    var pc = $("wbmPChips"), ac = $("wbmChips"), tc = $("wbmTChips"), cm = S.box === "drafts" ? null : cmFocus();
    tc.innerHTML = "";
    ac.setAttribute("aria-label", "按账号筛选");
    if (S.box === "drafts" || S.accounts.length < 2) {
      pc.innerHTML = ""; ac.innerHTML = "";
      if (cm) { ac.className = "wbm-chips wbm-tchips"; ac.setAttribute("aria-label", "按收件地址筛选"); ac.innerHTML = addrChips(cm); }
      return;
    }
    var provs = provsInUse(), h = "", allOn = provs.length < 2 ? !S.acct : !S.prov;
    var all = '<button type="button" class="chip' + (allOn ? " on" : "") + '" data-prov="" data-acct="" aria-pressed="' + (allOn ? "true" : "false") +
      '">全部<i>' + (totalUnread() || "") + "</i></button>";
    if (provs.length < 2) {
      // 只有一种服务商：和原来一样一排（全部 + 账号）
      pc.innerHTML = "";
      ac.className = "wbm-chips";
      ac.innerHTML = all + S.accounts.map(acctChip).join("");
      if (cm) { tc.innerHTML = addrChips(cm); }
      return;
    }
    // 第一排：服务商
    h = all;
    provs.forEach(function (id) {
      var p = provOf(id), list = S.accounts.filter(function (a) { return a.provider === id; }), n = 0;
      list.forEach(function (a) { n += (a.count || {}).unread || 0; });
      var on = S.prov === id;
      h += '<button type="button" class="chip wbm-prov' + (on ? " on" : "") + '" data-prov="' + esc(id) + '" aria-pressed="' + (on ? "true" : "false") +
        '" title="' + WBC.escAttr(p.label + " · " + list.length + " 个账号") + '">' + pvMark(id) + '<span class="wbm-cn">' + esc(p.short || p.label) + "</span>" +
        (n ? "<i>" + n + "</i>" : "") + chipErr(list) + "</button>";
    });
    pc.innerHTML = h;
    // 第二排：账号（选了服务商只列它的；只有一个账号不显示；「全部」按服务商分组，组之间一条细线）
    var accts = S.prov ? S.accounts.filter(function (a) { return a.provider === S.prov; }) : acctsGrouped(S.accounts);
    ac.className = "wbm-chips wbm-achips";
    if (accts.length < 2) {
      // 这一级只有一个账号：开了「所有地址」的 cloud-mail 就在这一级列收件地址
      ac.innerHTML = "";
      if (cm) { ac.className = "wbm-chips wbm-tchips"; ac.setAttribute("aria-label", "按收件地址筛选"); ac.innerHTML = addrChips(cm); }
      return;
    }
    h = ""; var last = null;
    accts.forEach(function (a) {
      if (last !== null && a.provider !== last) { h += '<span class="wbm-csep" aria-hidden="true"></span>'; }
      last = a.provider;
      h += acctChip(a);
    });
    ac.innerHTML = h;
    if (cm) { tc.innerHTML = addrChips(cm); }
  }
  function totalUnread() { var n = 0; S.accounts.forEach(function (a) { n += (a.count || {}).unread || 0; }); return n; }
  $("wbmPChips").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("button[data-prov]") : null;
    if (!b) { return; }
    S.prov = b.getAttribute("data-prov") || ""; S.acct = ""; S.to = "";
    saveFilter(); renderChips(); load(false);
  });
  function addrClick(e) {
    var b = e.target.closest ? e.target.closest("button[data-to]") : null;
    if (!b) { return false; }
    S.to = b.getAttribute("data-to") || "";
    saveFilter(); renderChips(); load(false);
    return true;
  }
  $("wbmTChips").addEventListener("click", addrClick);
  $("wbmChips").addEventListener("click", function (e) {
    if (addrClick(e)) { return; }
    var b = e.target.closest ? e.target.closest("button[data-acct]") : null;
    if (!b) { return; }
    S.to = "";
    var id = b.getAttribute("data-acct") || "";
    // 两排时再点一次选中的账号 = 取消，回到这个服务商（或全部）
    S.acct = (id && id === S.acct && $("wbmPChips").innerHTML) ? "" : id;
    if (!id) { S.prov = ""; }
    saveFilter(); renderChips(); load(false);
  });
  $("wbmUnread").addEventListener("click", function () {
    S.unread = !S.unread;
    this.className = "chip wbm-unread" + (S.unread ? " on" : "");
    this.setAttribute("aria-pressed", S.unread ? "true" : "false");
    load(false);
  });
  var qT = 0;
  $("wbmSearch").addEventListener("input", function () {
    var v = this.value;
    clearTimeout(qT);
    qT = setTimeout(function () { S.q = v.trim(); if (S.box === "drafts") { renderList(); } else { load(false); } }, 300);
  });

  function emptyHtml() {
    if (!S.accounts.length) {
      return '<div class="wbm-empty big"><b>还没有邮箱账号</b><p class="wb-sub-pill">可以接入多个邮箱（包括多个 Gmail），在这里统一看。</p>' +
        '<p class="wbm-tip">Gmail 可以直接「用 Google 登录」（或用应用专用密码），QQ / 163 要用「授权码」，添加时有指引。</p>' +
        '<button type="button" class="wbm-btn pri" data-act="add">添加邮箱</button></div>';
    }
    if (S.q) { return '<div class="wbm-empty wb-sub-pill">没有找到「' + esc(S.q) + '」相关的邮件（只搜本地缓存的）</div>'; }
    if (S.unread) { return '<div class="wbm-empty wb-sub-pill">没有未读邮件</div>'; }
    var a = S.acct ? acctOf(S.acct) : null, list = a ? [a] : S.accounts, h = "";
    var syncing = list.some(function (x) { return x.status && x.status.running; });
    var never = list.every(function (x) { return !(x.status && x.status.last_ok); });
    if (syncing && never) { return '<div class="wbm-empty wb-sub-pill">正在第一次同步，拉最近的邮件，稍等一下…</div>'; }
    list.forEach(function (x) {
      if (x.status && x.status.error && x.enabled) {
        h += '<p class="wbm-err-guide"><b>' + esc(x.name) + '</b>：' + esc(x.status.error) + (guideFor(x) ? '<br><small>' + esc(guideFor(x)) + '</small>' : "") + "</p>";
      }
    });
    return '<div class="wbm-empty wb-sub-pill">' + (h || "最近 " + ((a || S.accounts[0]).days || 30) + " 天没有邮件") + "</div>";
  }
  function rowHtml(m) {
    var who = m.from_name || m.from_addr || "（未知发件人）";
    return '<button type="button" class="wbm-row' + (m.unread ? " unread" : "") + (S.cur && S.cur.id === m.id ? " cur" : "") + '" data-id="' + esc(m.id) + '">' +
      '<span class="wbm-bar" style="background:' + color(m.color) + '" title="' + esc(m.account_name) + '"></span>' +
      '<span class="wbm-r-main"><span class="wbm-r-top"><span class="wbm-from">' + esc(who) + '</span>' +
      (S.accounts.length > 1 ? '<span class="wbm-acc" title="' + WBC.escAttr(((acctOf(m.account) || {}).user || m.account_name) + (m.provider ? " · " + provOf(m.provider).label : "")) + '">' +
        pvMark(m.provider) + '<i class="wbm-dot" style="background:' + color(m.color) + '"></i><span class="wbm-an">' +
        esc(acctOf(m.account) ? shortName(acctOf(m.account)) : m.account_name) + "</span></span>" : "") +
      '<span class="wbm-time">' + esc(when(m.date)) + "</span></span>" +
      '<span class="wbm-subj">' + (m.unread ? '<i class="wbm-new" aria-label="未读"></i>' : "") + esc(m.subject || "（无主题）") +
      (m.has_att ? '<span class="wbm-att" title="有附件">' + ICO.att + "</span>" : "") + "</span>" +
      '<span class="wbm-snip">' + (m.to_addr && !S.to && cmAll(m.account) ? '<span class="wbm-to" title="' + WBC.escAttr("收件地址 " + m.to_addr) + '">@' +
        esc(m.to_addr.split("@")[0]) + "</span>" : "") + esc(m.snippet || "") + "</span></span></button>";
  }
  function cmAll(id) { var a = acctOf(id); return !!(a && a.kind === "cloudmail" && a.cm_all); }
  function renderList() {
    var box = $("wbmList");
    renderDraftChip();
    if (S.box === "drafts") { renderDrafts(); return; }
    if (!S.items.length) { box.innerHTML = emptyHtml(); } else { box.innerHTML = S.items.map(rowHtml).join(""); }
    $("wbmMore").hidden = !S.more;
    var n = totalUnread();
    $("wbmSub").textContent = S.accounts.length ? (S.accounts.length + " 个账号" + (n ? " · " + n + " 封未读" : " · 没有未读")) : "多个邮箱统一收件，后台自动同步";
    var last = 0;
    S.accounts.forEach(function (a) { if (a.status && a.status.last_ok > last) { last = a.status.last_ok; } });
    $("wbmFoot").textContent = last ? "上次同步 " + when(last) + "；只显示本地缓存的邮件（每个账号默认最近 30 天、最多 500 封）" : "";
  }
  $("wbmList").addEventListener("click", function (e) {
    var add = e.target.closest ? e.target.closest("[data-act=add]") : null;
    if (add) { editAccount(null, add); return; }
    var dr = e.target.closest ? e.target.closest(".wbm-drow") : null;
    if (dr) { openDraft(dr.getAttribute("data-did"), dr); return; }
    var r = e.target.closest ? e.target.closest(".wbm-row") : null;
    if (r) { openMail(r.getAttribute("data-id"), r); }
  });
  $("wbmMore").addEventListener("click", function () { load(true); });

  function listUrl(append) {
    var u = "/api/mail/list?limit=" + (!append && S.liveN ? S.liveN : S.limit);   // liveN：实时更新时按已加载的条数重读
    if (S.acct) { u += "&account=" + encodeURIComponent(S.acct); }
    else if (S.prov) { u += "&provider=" + encodeURIComponent(S.prov); }
    if (S.to && cmFocus()) { u += "&to=" + encodeURIComponent(S.to); }
    if (S.unread) { u += "&unread=1"; }
    if (S.q) { u += "&q=" + encodeURIComponent(S.q); }
    if (append && S.items.length) { var l = S.items[S.items.length - 1]; u += "&before=" + l.date + ":" + l.id; }
    return u;
  }
  function load(append, quiet) {
    if (S.loading && append) { return; }
    S.loading = true;
    var seq = (S.seq = (S.seq || 0) + 1);
    if (!append && !quiet && !S.items.length) { $("wbmList").innerHTML = '<div class="wbm-empty wb-sub-pill">正在加载…</div>'; }
    return api("GET", listUrl(append)).then(function (r) {
      if (seq !== S.seq) { return; }
      S.loading = false;
      if (!r || r.ok === false) {
        if (!quiet) { $("wbmList").innerHTML = '<div class="wbm-empty wb-sub-pill err">' + esc((r && r.msg) || "加载失败") + "</div>"; }
        return;
      }
      S.accounts = r.accounts || [];
      S.settings = r.settings || {};
      if (r.providers) { S.providers = r.providers; }
      // 记住的筛选：账号 / 服务商不在了、账号换了分组、只剩一种服务商 → 清掉，按新的筛选再取一次
      var p0 = S.prov, a0 = S.acct, inUse = provsInUse();
      if (S.prov && (inUse.length < 2 || inUse.indexOf(S.prov) < 0)) { S.prov = ""; }
      if (S.acct && (!acctOf(S.acct) || (S.prov && acctPv(S.acct) !== S.prov))) { S.acct = ""; }
      var t0 = S.to, cmA = cmFocus();
      if (S.to && !(cmA && cmA.cm_addrs.some(function (x) { return x.addr === S.to; }))) { S.to = ""; }
      if (p0 !== S.prov || a0 !== S.acct || t0 !== S.to) { saveFilter(); load(false, quiet); return; }
      S.items = append ? S.items.concat(r.items || []) : (r.items || []);
      S.more = !!r.more;
      renderChips(); renderAlerts(); renderList();
      if (S.tab === "accounts") { renderAccounts(); }
      schedulePoll();
    });
  }

  /* ---------- 阅读 ---------- */
  function openMail(id, from) {
    if (!/^m[0-9a-f]{23}$/.test(id || "")) { return; }
    $("wbmRdTitle").textContent = "正在打开…";
    $("wbmRdMeta").innerHTML = ""; $("wbmRdBar").innerHTML = ""; $("wbmRdBody").innerHTML = '<div class="wbm-empty wb-sub-pill">正在加载…</div>';
    $("wbmRdAtts").hidden = true;
    $("wbmRdDel").disabled = true;
    if (!$("wbmRdMask").classList.contains("open")) { openDlg("wbmRdMask", from); }
    api("GET", "/api/mail/get?id=" + id).then(function (r) {
      if (!r || r.ok === false) {
        $("wbmRdTitle").textContent = "打不开";
        $("wbmRdBody").innerHTML = '<div class="wbm-empty wb-sub-pill err">' + esc((r && r.msg) || "加载失败") + "</div>";
        return;
      }
      var m = r.msg;
      S.cur = m; syncUrl();
      var tr = m.trash || {}, del = $("wbmRdDel");
      del.disabled = tr.can === false;
      del.title = tr.note || "";
      del.setAttribute("aria-label", tr.permanent ? "删除（永久删除，cloud-mail 没有垃圾箱）" : "删除（移到垃圾箱，可撤销）");
      $("wbmRdTitle").textContent = m.subject || "（无主题）";
      $("wbmRdMeta").innerHTML =
        '<div><b>' + esc(m.from_name || m.from_addr || "（未知）") + '</b>' + (m.from_name && m.from_addr ? ' <span class="wbm-mute">&lt;' + esc(m.from_addr) + "&gt;</span>" : "") + "</div>" +
        '<div class="wbm-mute">' + esc(fullTime(m.date)) + ' · ' + pvMark(m.provider) + '<i class="wbm-dot" style="background:' + color(m.color) + '"></i>' +
        '<span title="' + WBC.escAttr(m.account_user || m.account_name) + '">' + esc(m.account_name) + "</span>" +
        (m.to_addr && cmAll(m.account) ? ' · 收件地址 <b class="wbm-to-b">' + esc(m.to_addr) + "</b>" :
          (m.to ? " · 收件人 " + esc(m.to.length > 80 ? m.to.slice(0, 80) + "…" : m.to) : "")) + (m.cc ? " · 抄送 " + esc(m.cc.slice(0, 60)) : "") + "</div>";
      var bar = "";
      if (m.otp && /^[A-Za-z0-9]{4,8}$/.test(m.otp)) {   // 2026-12-05：识别到验证码，顶部醒目条 + 复制
        bar += '<div class="wbm-otp" role="group" aria-label="验证码"><span class="wbm-otp-l">验证码</span>' +
          '<b class="wbm-otp-c" id="wbmOtpCode">' + esc(m.otp) + '</b><button type="button" class="wbm-btn sm pri wbm-otp-b" id="wbmOtpCopy" data-code="' +
          WBC.escAttr(m.otp) + '">复制</button></div>';
      }
      if (m.body_error) { bar += '<div class="wbm-warn">' + esc(m.body_error) + "</div>"; }
      if (m.body_state === "partial") { bar += '<div class="wbm-warn">正文太长，只显示了前面一部分</div>'; }
      if (m.blocked > 0) { bar += '<div class="wbm-imgbar">已拦截 ' + m.blocked + ' 张远程图片（防追踪）<button type="button" class="wbm-btn sm" id="wbmShowImg">显示图片</button></div>'; }
      $("wbmRdBar").innerHTML = bar;
      showBody(m, false);
      var atts = m.atts || [];
      if (atts.length) {
        $("wbmRdAtts").innerHTML = '<div class="wbm-atts-h">' + ICO.att + " 附件 " + atts.length + " 个</div>" + atts.map(function (a) {
          return '<a class="wbm-attf" href="/api/mail/att?id=' + m.id + "&amp;i=" + a.i + '" download="' + WBC.escAttr(a.name) + '">' + ICO.dl +
            '<span class="wbm-attn">' + esc(a.name) + '</span><small>' + human(a.size) + "</small></a>";
        }).join("");
        $("wbmRdAtts").hidden = false;
      }
      if (m.unread) {
        api("POST", "/api/mail/read", { ids: [m.id], read: true }).then(function () { markLocal(m.id, false); });
      }
    });
  }
  function showBody(m, img) {
    var f = document.createElement("iframe");
    f.className = "wbm-frame";
    f.setAttribute("sandbox", "allow-popups allow-popups-to-escape-sandbox");
    f.setAttribute("referrerpolicy", "no-referrer");
    f.setAttribute("title", "邮件正文");
    f.src = "/api/mail/body?id=" + m.id + (img ? "&img=1" : "");
    var b = $("wbmRdBody");
    b.innerHTML = "";
    b.appendChild(f);
  }
  function copyText(v) {   // navigator.clipboard 不可用 / 被拒时 textarea + execCommand 兜底
    var old = function () {
      var t = document.createElement("textarea"), ok = false;
      t.value = v; t.setAttribute("readonly", ""); t.style.position = "fixed"; t.style.top = "-1000px"; t.style.opacity = "0";
      document.body.appendChild(t);
      try { t.select(); t.setSelectionRange(0, v.length); ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(t);
      if (ok) { toast("已复制"); } else { toast("没复制成，请长按验证码手动复制", true); }
    };
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      navigator.clipboard.writeText(v).then(function () { toast("已复制"); }, old);
    } else { old(); }
  }
  $("wbmRdBar").addEventListener("click", function (e) {
    var cb = e.target && e.target.closest ? e.target.closest("#wbmOtpCopy") : null;
    if (cb) { copyText(cb.getAttribute("data-code") || ""); return; }
    if (e.target && e.target.id === "wbmShowImg" && S.cur) {
      showBody(S.cur, true);
      e.target.parentNode.innerHTML = "已显示远程图片（发件人可能会知道你打开了这封邮件）";
    }
  });
  function markLocal(id, unread) {
    S.items.forEach(function (x) { if (x.id === id) { x.unread = unread; } });
    var it = null;
    S.items.forEach(function (x) { if (x.id === id) { it = x; } });
    if (it) { var a = acctOf(it.account); if (a && a.count) { a.count.unread = Math.max(0, (a.count.unread || 0) + (unread ? 1 : -1)); } }
    renderChips(); renderList();
  }
  $("wbmRdUnread").addEventListener("click", function () {
    var m = S.cur;
    if (!m) { return; }
    api("POST", "/api/mail/read", { ids: [m.id], read: false }).then(function (r) {
      if (r && r.ok) { markLocal(m.id, true); closeDlg("wbmRdMask"); toast("已标为未读"); } else { toast((r && r.msg) || "没改成", true); }
    });
  });
  /* ---------- 删除：移到垃圾箱 / cloud-mail 永久删除（2026-12-03） ---------- */
  var UNDO_MS = 8000;
  function dropItem(id) {
    var keep = [], gone = null;
    S.items.forEach(function (x) { if (x.id === id) { gone = x; } else { keep.push(x); } });
    S.items = keep;
    if (gone && gone.unread) { var a = acctOf(gone.account); if (a && a.count) { a.count.unread = Math.max(0, (a.count.unread || 0) - 1); } }
    renderChips(); renderList();
  }
  function hideUndo() { var b = $("wbmUndo"); clearTimeout(b._t); b.hidden = true; b._id = ""; }
  function showUndo(text, id) {
    var b = $("wbmUndo");
    $("wbmUndoT").textContent = text;
    $("wbmUndoBtn").disabled = false;
    b._id = id; b.hidden = false;
    clearTimeout(b._t);
    b._t = setTimeout(hideUndo, UNDO_MS);
  }
  $("wbmUndoBtn").addEventListener("click", function () {
    var b = $("wbmUndo"), id = b._id, btn = this;
    if (!id) { return; }
    btn.disabled = true; clearTimeout(b._t);
    api("POST", "/api/mail/untrash", { id: id }).then(function (r) {
      hideUndo();
      if (!r || !r.ok) { toast((r && r.msg) || "没撤销成", true); return; }
      toast(r.msg || "已移回收件箱");
      load(false, true);
    });
  });
  function doTrash(m, permanent, btn) {
    btn.disabled = true;
    api("POST", "/api/mail/trash", permanent ? { id: m.id, confirm: true } : { id: m.id }).then(function (r) {
      btn.disabled = false;
      if (r && r.code === "need_confirm" && !permanent) { askPermanent(m, $("wbmRdDel")); return; }
      if (!r || !r.ok) { toast((r && r.msg) || "没删成", true); return; }
      if (permanent) { closeDlg("wbmCfMask"); }
      closeDlg("wbmRdMask");
      dropItem(m.id);
      if (r.undoable) { showUndo(r.msg || "已移到垃圾箱", m.id); } else { hideUndo(); toast(r.msg || "已删除"); }
      load(false, true);
    });
  }
  function askPermanent(m, from) {
    $("wbmCfTitle").textContent = "永久删除这封邮件？";
    $("wbmCfBody").innerHTML = "<p>「<b>" + esc(m.subject || "（无主题）") + "</b>」</p>" +
      '<p class="wbm-mute">' + esc(m.account_name || "") + " 是 cloud-mail 邮箱，它没有垃圾箱：删除是永久的，删了在工作台和 cloud-mail 里都找不回来，也不能撤销。</p>";
    $("wbmCfOk").textContent = "永久删除";
    $("wbmCfOk").disabled = false;
    $("wbmCfOk").onclick = function () { doTrash(m, true, this); };
    openDlg("wbmCfMask", from);
  }
  $("wbmRdDel").addEventListener("click", function () {
    var m = S.cur;
    if (!m || this.disabled) { return; }
    if ((m.trash || {}).permanent) { askPermanent(m, this); return; }
    doTrash(m, false, this);
  });
  $("wbmRdAsk").addEventListener("click", function () {
    var m = S.cur;
    if (!m) { return; }
    if (!window.WBHandoff) { toast("交给 Agent 的弹窗还没加载好，稍等再点", true); return; }
    window.WBHandoff.open({
      plugin: "mail", from: this, title: "把这封邮件交给 Agent",
      objects: [{ type: "mail", id: m.id, name: (m.subject || "（无主题）").slice(0, 120),
        summary: ((m.from_name || m.from_addr || "") + " · " + m.account_name + " · " + fullTime(m.date)).slice(0, 500) }],
      templates: [
        ["总结要点", "请总结这封邮件的要点：对方是谁、要什么、有没有截止时间、需要我决定什么。"],
        ["起草回复", "请帮我起草一封回复（中文，语气专业、简洁），用 mail.draft_save 存成草稿，再告诉我要点；我在邮箱「草稿」里检查后自己发送。"],
        ["提取待办", "请从这封邮件里提取需要我做的事，有日期的用 todos.create 建成待办，并告诉我建了哪些。"],
        ["翻译", "请把这封邮件翻译成中文（原文是中文就翻成英文），保留格式。"]
      ],
      onDone: function (r) { toast("已发给 " + ((r && r.agent_name) || "Agent")); }
    });
  });

  /* ---------- 回信：草稿（2026-12-02，先草稿、后确认发送） ---------- */
  function dsay(t, err) { var m = $("wbmDfMsg"); m.textContent = t || ""; m.className = "wbm-msg" + (err ? " err" : ""); }
  var DST = { draft: "草稿", sending: "发送中", sent: "已发送", failed: "发送失败" };
  function pendingN() { return (S.dcounts.draft || 0) + (S.dcounts.failed || 0); }
  function renderDraftChip() {
    var c = $("wbmDraftChip"), on = S.box === "drafts", n = pendingN();
    c.className = "chip wbm-dchip" + (on ? " on" : "") + (S.dcounts.agent_pending ? " agent" : "");
    c.setAttribute("aria-pressed", on ? "true" : "false");
    c.title = S.dcounts.agent_pending ? S.dcounts.agent_pending + " 封 Agent 起草的草稿等你确认" : "草稿";
    $("wbmDraftN").textContent = n ? String(n) : "";
    $("wbmUnread").hidden = on;
    $("wbmCompose").hidden = !on;
    $("wbmSearch").placeholder = on ? "搜草稿的主题、收件人" : "搜主题、发件人、摘要";
  }
  function loadDrafts() {
    return api("GET", "/api/mail/drafts").then(function (r) {
      if (!r || r.ok === false) { if (S.box === "drafts") { $("wbmList").innerHTML = '<div class="wbm-empty wb-sub-pill err">' + esc((r && r.msg) || "草稿加载失败") + "</div>"; } return; }
      S.drafts = r.items || []; S.dcounts = r.counts || {}; S.dmax = r.text_max || 16000;
      if (r.att) { S.att = r.att; }
      renderDraftChip();
      if (S.box === "drafts") { renderDrafts(); }
    });
  }
  function draftRow(d) {
    var who = d.to ? "给 " + d.to : "（还没填收件人）";
    var tag = d.source === "agent" ? '<span class="wbm-tag ag" title="Agent 起草">' + esc((d.by_name || "Agent") + " 起草") + "</span>" : "";
    var st = d.status !== "draft" ? '<span class="wbm-tag st-' + esc(d.status) + '">' + esc(DST[d.status] || d.status) + "</span>" : "";
    return '<button type="button" class="wbm-row wbm-drow' + (d.status === "sent" ? " done" : "") + (d.source === "agent" && d.status !== "sent" ? " agent" : "") +
      '" data-did="' + esc(d.id) + '"><span class="wbm-bar" style="background:' + color(d.color) + '" title="' + esc(d.account_name) + '"></span>' +
      '<span class="wbm-r-main"><span class="wbm-r-top"><span class="wbm-from">' + esc(who) + "</span>" + tag + st +
      '<span class="wbm-time">' + esc(when(d.status === "sent" ? d.sent_at : d.updated)) + "</span></span>" +
      '<span class="wbm-subj">' + esc(d.subject || "（无主题）") + (d.att_n ? ' <span class="wbm-clip" title="' + d.att_n + ' 个附件">' + ICO.att + d.att_n + "</span>" : "") + "</span>" +
      '<span class="wbm-snip">' + (d.status === "failed" && d.error ? '<b class="wbm-derr">' + esc(d.error) + "</b> " : "") +
      (d.account_name ? "发件 " + pvMark(d.provider || acctPv(d.account)) + esc(d.account_name) + " · " : "未选发件账号 · ") + esc(d.snippet || "") + "</span></span></button>";
  }
  function renderDrafts() {
    var q = (S.q || "").toLowerCase(), rows = S.drafts.filter(function (d) {
      return !q || ((d.subject || "") + " " + (d.to || "") + " " + (d.cc || "") + " " + (d.by_name || "")).toLowerCase().indexOf(q) >= 0;
    });
    $("wbmMore").hidden = true;
    $("wbmFoot").textContent = S.drafts.length ? "Agent 只能写草稿：要你在这里检查、点「发送」并在确认框里核对后才会发出。已发送的记录保留最近 50 条。" : "";
    if (!rows.length) {
      $("wbmList").innerHTML = '<div class="wbm-empty wb-sub-pill">' + (q ? "没有找到「" + esc(S.q) + "」相关的草稿" :
        "还没有草稿。打开一封邮件点「回复」，或点「让 Agent 起草」让 Agent 先写一封。") + "</div>";
      return;
    }
    $("wbmList").innerHTML = rows.map(draftRow).join("");
  }
  $("wbmDraftChip").addEventListener("click", function () {
    S.box = S.box === "drafts" ? "" : "drafts";
    syncUrl(); renderChips(); renderList();
    if (S.box === "drafts") { loadDrafts(); } else { load(false, true); }
  });
  $("wbmCompose").addEventListener("click", function () {
    var a = null;
    S.accounts.some(function (x) { if (x.send && x.send.can_send && x.enabled) { a = x; return true; } return false; });
    showEditor({ id: "", account: a ? a.id : "", to: "", cc: "", subject: "", text: "", source: "user", status: "draft" }, this);
  });

  function acctOptions(cur) {
    var h = '<option value="">选择发件账号…</option>';
    S.accounts.forEach(function (a) {
      var ok = a.send && a.send.can_send;
      h += '<option value="' + esc(a.id) + '"' + (a.id === cur ? " selected" : "") + (ok ? "" : " disabled") + ">" +
        esc(a.name + "（" + a.user + "）" + (ok ? "" : " · 不支持发信")) + "</option>";
    });
    return h;
  }
  function viaText() {
    var a = acctOf($("wbmDfAcct").value);
    if (!a) { return "选一个账号，用它的身份发出"; }
    var s = a.send || {}, d = S.draft || {}, f = a.user;
    if (a.kind === "cloudmail" && d.from && d.account === a.id) { f = d.from; }
    return s.can_send ? "用 " + f + " 发 · " + (s.label || "") + (a.kind === "cloudmail" && d.from_note && d.account === a.id ? "。" + d.from_note : "") :
      (s.note || "这类账号不支持发信");
  }
  function countText() {
    var n = $("wbmDfText").value.length, mx = S.dmax || 16000;
    $("wbmDfN").textContent = n + " / " + mx + " 字";
    $("wbmDfN").className = n > mx ? "over" : "";
  }
  function showEditor(d, from) {
    S.draft = d; S.dirty = false;
    WBC.staleBar($("wbmDfForm"), null);   // 上一封的「刚被改过」提示条不留
    var ro = d.status === "sent" || d.status === "sending";
    $("wbmDfTitle").textContent = ro ? (d.status === "sent" ? "已发送" : "发送中") :
      (d.id ? (d.is_reply ? "回信草稿" : (d.is_forward ? "转发草稿" : "草稿")) : (d.is_reply ? "回复" : (d.is_forward ? "转发" : "写邮件")));
    var meta = "";
    if (d.source === "agent") {
      meta += '<span class="wbm-tag ag">' + esc((d.by_name || "Agent") + " 起草") + "</span>" +
        (d.user_edited ? '<span class="wbm-mute">你改过</span>' : (ro ? "" : '<span class="wbm-mute">Agent 只能写草稿，核对无误再点「发送」</span>'));
    }
    if (d.is_reply && d.reply_subject) { meta += '<span class="wbm-mute">回复：' + esc(d.reply_subject) + "</span>"; }
    if (d.is_forward && d.fwd_subject) { meta += '<span class="wbm-mute">转发：' + esc(d.fwd_subject) + "</span>"; }
    if (d.status === "failed" && d.error) { meta += '<div class="wbm-warn">上次发送失败：' + esc(d.error) + "</div>"; }
    if (d.status === "sent") { meta += '<span class="wbm-mute">' + esc(fullTime(d.sent_at)) + " 发出</span>"; }
    $("wbmDfMeta").innerHTML = meta;
    $("wbmDfAcct").innerHTML = acctOptions(d.account);
    $("wbmDfTo").value = d.to || ""; $("wbmDfCc").value = d.cc || "";
    $("wbmDfSubj").value = d.subject || ""; $("wbmDfText").value = d.text || "";
    ["wbmDfAcct", "wbmDfTo", "wbmDfCc", "wbmDfSubj", "wbmDfText"].forEach(function (id) { $(id).disabled = ro; });
    $("wbmDfVia").textContent = viaText();
    $("wbmDfSave").hidden = ro; $("wbmDfSend").hidden = ro;
    $("wbmDfSend").textContent = d.status === "failed" ? "重新发送" : "发送";
    $("wbmDfDel").hidden = !d.id || d.status === "sending";
    countText(); dsay("");
    S.ups = []; renderAtts();
    if (!$("wbmDfMask").classList.contains("open")) { openDlg("wbmDfMask", from); }
    syncUrl();
    if (!ro) {
      setTimeout(function () {
        try {
          var t = $("wbmDfText");
          if (!$("wbmDfTo").value) { $("wbmDfTo").focus(); } else { t.focus(); t.setSelectionRange(0, 0); t.scrollTop = 0; }
        } catch (e) {}
      }, 120);
    }
  }
  function openDraft(id, from) {
    if (!/^d[0-9a-f]{12}$/.test(id || "")) { return; }
    api("GET", "/api/mail/draft?id=" + id).then(function (r) {
      if (!r || !r.ok) { toast((r && r.msg) || "草稿打不开", true); return; }
      showEditor(r.draft, from);
    });
  }
  ["wbmDfAcct", "wbmDfTo", "wbmDfCc", "wbmDfSubj", "wbmDfText"].forEach(function (id) {
    $(id).addEventListener("input", function () { S.dirty = true; if (id === "wbmDfText") { countText(); } });
  });
  $("wbmDfAcct").addEventListener("change", function () { S.dirty = true; $("wbmDfVia").textContent = viaText(); });
  function editorBody() {
    var d = S.draft || {}, o = { account: $("wbmDfAcct").value, to: $("wbmDfTo").value, cc: $("wbmDfCc").value,
      subject: $("wbmDfSubj").value, text: $("wbmDfText").value };
    if (d.id) { o.id = d.id; } else {
      if (d.reply_to) { o.reply_to = d.reply_to; }
      if (d.fwd_of) { o.forward_of = d.fwd_of; }
      if (d.reply_to || d.fwd_of) { o.orig_atts = origSel(d); }
    }
    return o;
  }
  function saveDraft(quiet) {
    var d = S.draft;
    if (!d) { return Promise.resolve(null); }
    if (d.id && !S.dirty) { return Promise.resolve(d); }
    if ($("wbmDfText").value.length > (S.dmax || 16000)) { dsay("正文太长，最多 " + (S.dmax || 16000) + " 字", true); return Promise.resolve(null); }
    if (!quiet) { dsay("正在保存…"); }
    return api("POST", "/api/mail/draft/save", editorBody()).then(function (r) {
      if (!r || !r.ok) { dsay((r && r.msg) || "没保存成", true); return null; }
      var keep = S.draft && S.draft.reply_subject;
      S.draft = r.draft; S.dirty = false;
      if (!S.draft.reply_subject && keep) { S.draft.reply_subject = keep; }
      renderAtts();
      S.dcounts = r.counts || S.dcounts;
      $("wbmDfDel").hidden = false;
      if (!quiet) { dsay("已保存"); }
      syncUrl(); loadDrafts();
      return S.draft;
    });
  }
  $("wbmDfSave").addEventListener("click", function () {
    var b = this; b.disabled = true;
    saveDraft(false).then(function () { b.disabled = false; });
  });
  $("wbmDfDel").addEventListener("click", function () {
    var d = S.draft;
    if (!d || !d.id) { closeDlg("wbmDfMask"); return; }
    $("wbmCfTitle").textContent = "删除草稿";
    $("wbmCfBody").innerHTML = "<p>删除「<b>" + esc(d.subject || "（无主题）") + "</b>」" + (d.status === "sent" ? "这条已发送记录" : "这封草稿") + "？</p>" +
      '<p class="wbm-mute">' + (d.status === "sent" ? "只删工作台里的记录，已经发出去的信收不回来。" : "删掉就没了，不会发出。") + "</p>";
    $("wbmCfOk").textContent = "删除";
    $("wbmCfOk").onclick = function () {
      var ok = this; ok.disabled = true;
      api("POST", "/api/mail/draft/delete", { id: d.id }).then(function (r) {
        ok.disabled = false;
        if (!r || !r.ok) { toast((r && r.msg) || "没删成", true); return; }
        closeDlg("wbmCfMask"); closeDlg("wbmDfMask");
        S.dcounts = r.counts || S.dcounts;
        toast("已删除"); loadDrafts();
      });
    };
    openDlg("wbmCfMask", this);
  });
  $("wbmDfSend").addEventListener("click", function () {
    var b = this;
    if (!$("wbmDfAcct").value) { dsay("先选发件账号", true); return; }
    if (!$("wbmDfTo").value.trim()) { dsay("先填收件人", true); return; }
    b.disabled = true;
    saveDraft(true).then(function (d) {
      if (!d) { b.disabled = false; return; }
      dsay("正在核对…");
      return api("POST", "/api/mail/draft/prepare", { id: d.id }).then(function (r) {
        b.disabled = false;
        if (!r || !r.ok) { dsay((r && r.msg) || "现在发不了", true); return; }
        dsay("");
        showConfirm(r.confirm, b);
      });
    });
  });
  function cfRow(k, v, cls) { return '<div class="wbm-sd-r' + (cls ? " " + cls : "") + '"><b>' + k + "</b><span>" + v + "</span></div>"; }
  function showConfirm(c, from) {
    S.confirm = c;
    var h = "";
    if (c.source === "agent") { h += '<div class="wbm-sd-ag">这封是 <b>' + esc(c.by_name || "Agent") + "</b> 起草的：确认收件人和内容都没问题再发。</div>"; }
    h += cfRow("发件账号", pvMark(c.provider || acctPv(c.account)) + '<i class="wbm-dot" style="background:' + color(c.color) + '"></i>' + esc(c.account_name) + ' <span class="wbm-mute">&lt;' + esc(c.from) + "&gt;</span>");
    if (c.from_note) { h += cfRow("发件地址", '<span class="wbm-mute">' + esc(c.from_note) + "</span>"); }
    h += cfRow("收件人", esc(c.to), "strong");
    if (c.cc) { h += cfRow("抄送", esc(c.cc)); }
    h += cfRow("主题", esc(c.subject), "strong");
    h += cfRow("正文", '<span class="wbm-sd-head">' + esc((c.head || "").replace(/^\s+/, "")) + (c.chars > c.head.length ? "…" : "") + "</span><small>共 " + c.chars + " 字</small>");
    if (c.atts && c.atts.length) {
      h += cfRow("附件 " + c.atts.length + " 个", '<ul class="wbm-sd-atts">' + c.atts.map(function (a) {
        return "<li>" + ICO.att + '<span class="wbm-attn">' + esc(a.name) + "</span><small>" + (a.kind === "orig" ? "原信 · " : "") + human(a.size) + "</small></li>";
      }).join("") + '</ul><small>合计 ' + human(c.att_size) + (c.att_orig ? "；原信附件发送时从邮箱服务器现取，取不到就不发并提示你" : "") + "</small>", "atts");
    }
    h += '<p class="wbm-sd-note">发出后收不回来。' + (c.via ? "经 " + esc(c.via) + " 发出。" : "") + "</p>";
    $("wbmSdBody").innerHTML = h;
    $("wbmSdMsg").textContent = ""; $("wbmSdMsg").className = "wbm-msg";
    $("wbmSdOk").disabled = false; $("wbmSdOk").textContent = "确认发送";
    openDlg("wbmSdMask", from);
    setTimeout(function () { try { $("wbmSdOk").focus(); } catch (e) {} }, 120);
  }
  $("wbmSdOk").addEventListener("click", function () {
    var b = this, c = S.confirm;
    if (!c) { return; }
    S.confirm = null;
    b.disabled = true; b.textContent = "正在发送…";
    $("wbmSdMsg").textContent = "";
    api("POST", "/api/mail/draft/send", { id: c.id, confirm: c.token }).then(function (r) {
      b.textContent = "确认发送";
      if (r && r.ok) {
        closeDlg("wbmSdMask"); closeDlg("wbmDfMask");
        toast(r.msg || "已发出");
        loadDrafts();
        return;
      }
      b.disabled = true;
      var m = $("wbmSdMsg"); m.textContent = (r && r.msg) || "发送失败"; m.className = "wbm-msg err";
      if (r && r.draft && S.draft && S.draft.id === r.draft.id) { S.draft = r.draft; }
      loadDrafts();
      setTimeout(function () { if ($("wbmSdMask").classList.contains("open")) { closeDlg("wbmSdMask"); if (S.draft) { showEditor(S.draft, null); dsay((r && r.msg) || "发送失败", true); } } }, 2600);
    });
  });

  /* ---------- 附件（2026-12-02 第二版） ---------- */
  function origSel(d) {
    var out = [];
    (d.src_atts || []).forEach(function (x) { if (x.on) { out.push(x.i); } });
    return out;
  }
  function attTag(a) {
    if (a.kind === "orig") { return '<span class="wbm-tag">原信</span>'; }
    if (a.src === "files") { return '<span class="wbm-tag">快传</span>'; }
    return "";
  }
  function renderAtts() {
    var d = S.draft || {}, ro = d.status === "sent" || d.status === "sending", L = S.att || {};
    var atts = d.atts || [], tot = 0;
    atts.forEach(function (a) { tot += a.size || 0; });
    $("wbmDfAttN").textContent = atts.length ? atts.length + " 个 · " + human(tot) + " / 约 " + human(L.raw_cap || 0) : "单个 ≤" + human(L.one_max || 0) + "，合计约 " + human(L.raw_cap || 0) + " 以内";
    $("wbmDfAdd").hidden = ro; $("wbmDfFiles").hidden = ro || !L.files_on;
    var src = d.src_atts || [], oh = "";
    if (src.length && !ro) {
      oh = '<div class="wbm-df-oh">带上原信附件' + (d.is_forward ? "" : "（回复默认不带）") + "</div>" + src.map(function (x) {
        return '<label class="wbm-df-oc"><input type="checkbox" data-oi="' + x.i + '"' + (x.on ? " checked" : "") + ">" +
          '<span class="wbm-attn">' + esc(x.name) + "</span><small>" + human(x.size) + "</small></label>";
      }).join("");
    } else if (d.src_gone && !ro) {
      oh = '<div class="wbm-mute">原信已不在本地缓存里，带不了原信附件</div>';
    }
    $("wbmDfOrig").innerHTML = oh; $("wbmDfOrig").hidden = !oh;
    var li = atts.filter(function (a) { return a.kind !== "orig"; }).map(function (a) {
      return '<li class="wbm-df-a">' + ICO.att + '<span class="wbm-attn" title="' + WBC.escAttr(a.name) + '">' + esc(a.name) + "</span>" + attTag(a) +
        "<small>" + human(a.size) + "</small>" + (ro ? "" : '<button type="button" class="wbm-ax" data-aid="' + esc(a.id) + '" aria-label="去掉 ' + WBC.escAttr(a.name) + '">×</button>') + "</li>";
    });
    if (ro) {
      atts.filter(function (a) { return a.kind === "orig"; }).forEach(function (a) {
        li.push('<li class="wbm-df-a">' + ICO.att + '<span class="wbm-attn">' + esc(a.name) + "</span>" + attTag(a) + "<small>" + human(a.size) + "</small></li>");
      });
    }
    S.ups.forEach(function (u) {
      li.push('<li class="wbm-df-a up' + (u.err ? " err" : "") + '">' + ICO.att + '<span class="wbm-attn">' + esc(u.name) + "</span>" +
        (u.err ? '<small class="wbm-derr">' + esc(u.err) + "</small>" : '<span class="wbm-prog"><i style="width:' + Math.round(u.pct || 0) + '%"></i></span><small>' + Math.round(u.pct || 0) + "%</small>") +
        (u.err ? '<button type="button" class="wbm-ax" data-uerr="' + u.k + '" aria-label="关掉">×</button>' : "") + "</li>");
    });
    $("wbmDfAList").innerHTML = li.join("");
    $("wbmDfAtts").hidden = ro && !atts.length;
  }
  function ensureSaved() {   // 加附件前先把草稿存下来（新回复 / 转发 / 新信还没有 id）
    var d = S.draft;
    if (!d) { return Promise.resolve(null); }
    if (!d.id) { S.dirty = true; }
    return saveDraft(true);
  }
  function upOne(d, f) {
    return new Promise(function (res) {
      var u = { k: String(Date.now()) + Math.random(), name: f.name || "附件", pct: 0 };
      S.ups.push(u); renderAtts();
      var x = new XMLHttpRequest();
      x.open("POST", "/api/mail/att/upload?draft=" + encodeURIComponent(d.id) + "&name=" + encodeURIComponent(f.name || "附件"));
      x.setRequestHeader("X-WB", "1");
      x.setRequestHeader("Content-Type", "application/octet-stream");
      x.upload.onprogress = function (e) { if (e.lengthComputable) { u.pct = e.loaded * 100 / e.total; renderAtts(); } };
      x.onload = function () {
        var r = null;
        try { r = JSON.parse(x.responseText); } catch (e) {}
        if (r && r.ok) {
          S.ups = S.ups.filter(function (y) { return y !== u; });
          if (S.draft && S.draft.id === r.draft.id) { S.draft.atts = r.draft.atts; S.draft.rev = r.draft.rev; S.draft.status = r.draft.status; }
          renderAtts(); res(true); return;
        }
        u.err = (r && r.msg) || ("上传失败（" + x.status + "）"); renderAtts(); res(false);
      };
      x.onerror = function () { u.err = "网络断了，没传上去"; renderAtts(); res(false); };
      x.send(f);
    });
  }
  $("wbmDfAdd").addEventListener("click", function () { $("wbmDfFile").value = ""; $("wbmDfFile").click(); });
  $("wbmDfFile").addEventListener("change", function () {
    var fs = Array.prototype.slice.call(this.files || []), L = S.att || {};
    if (!fs.length) { return; }
    var ok = [];
    fs.forEach(function (f) {
      if (!f.size) { S.ups.push({ k: String(Math.random()), name: f.name, err: "是空文件" }); }
      else if (f.size > (L.one_max || 0)) { S.ups.push({ k: String(Math.random()), name: f.name, err: "太大（" + human(f.size) + "），单个最多 " + human(L.one_max) }); }
      else { ok.push(f); }
    });
    renderAtts();
    if (!ok.length) { return; }
    dsay("正在保存草稿…");
    ensureSaved().then(function (d) {
      if (!d) { return; }
      dsay("");
      var i = 0;
      (function next() {
        if (i >= ok.length || !S.draft || S.draft.id !== d.id) { loadDrafts(); return; }
        upOne(d, ok[i++]).then(next);
      })();
    });
  });
  $("wbmDfAList").addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest(".wbm-ax");
    if (!b || !S.draft) { return; }
    var ue = b.getAttribute("data-uerr");
    if (ue) { S.ups = S.ups.filter(function (u) { return u.k !== ue; }); renderAtts(); return; }
    b.disabled = true;
    api("POST", "/api/mail/att/remove", { draft: S.draft.id, att: b.getAttribute("data-aid") }).then(function (r) {
      if (!r || !r.ok) { b.disabled = false; dsay((r && r.msg) || "没去掉", true); return; }
      S.draft.atts = r.draft.atts; S.draft.rev = r.draft.rev; renderAtts(); loadDrafts();
    });
  });
  $("wbmDfOrig").addEventListener("change", function (e) {
    var cb = e.target, d = S.draft;
    if (!cb || !cb.hasAttribute("data-oi") || !d) { return; }
    var i = parseInt(cb.getAttribute("data-oi"), 10);
    (d.src_atts || []).forEach(function (x) { if (x.i === i) { x.on = cb.checked; } });
    if (!d.id) { return; }   // 还没存：保存 / 发送时一起带上
    api("POST", "/api/mail/draft/save", { id: d.id, orig_atts: origSel(d) }).then(function (r) {
      if (!r || !r.ok) { cb.checked = !cb.checked; (d.src_atts || []).forEach(function (x) { if (x.i === i) { x.on = cb.checked; } }); dsay((r && r.msg) || "没改成", true); return; }
      S.draft.atts = r.draft.atts; S.draft.rev = r.draft.rev; S.draft.src_atts = r.draft.src_atts; renderAtts();
    });
  });
  /* 从快传选 */
  var FP = { items: [], sel: {} };
  function fpRender() {
    var q = ($("wbmFpQ").value || "").toLowerCase(), n = 0;
    var rows = FP.items.filter(function (x) { return !q || x.name.toLowerCase().indexOf(q) >= 0; });
    $("wbmFpList").innerHTML = rows.length ? rows.map(function (x) {
      var on = !!FP.sel[x.id];
      return '<label class="wbm-fp-row' + (x.too_big ? " off" : "") + '"><input type="checkbox" data-fid="' + esc(x.id) + '"' + (on ? " checked" : "") + (x.too_big ? " disabled" : "") + ">" +
        '<span class="wbm-attn">' + esc(x.name) + "</span><small>" + (x.too_big ? "太大 · " : "") + human(x.size) + " · " + esc(when(x.created)) + "</small></label>";
    }).join("") : '<div class="wbm-empty wb-sub-pill">' + (FP.items.length ? "没有找到" : "快传里还没有文件") + "</div>";
    Object.keys(FP.sel).forEach(function (k) { if (FP.sel[k]) { n++; } });
    $("wbmFpOk").disabled = !n; $("wbmFpOk").textContent = n ? "添加 " + n + " 个" : "添加";
  }
  $("wbmDfFiles").addEventListener("click", function () {
    var b = this;
    FP.sel = {}; FP.items = []; $("wbmFpQ").value = ""; $("wbmFpMsg").textContent = "";
    $("wbmFpList").innerHTML = '<div class="wbm-empty wb-sub-pill">正在加载…</div>'; $("wbmFpOk").disabled = true;
    openDlg("wbmFpMask", b);
    api("GET", "/api/mail/att/files").then(function (r) {
      if (!r || !r.ok || !r.enabled) { $("wbmFpList").innerHTML = '<div class="wbm-empty wb-sub-pill err">' + esc((r && r.msg) || "快传加载失败") + "</div>"; return; }
      FP.items = r.items || []; fpRender();
    });
  });
  $("wbmFpQ").addEventListener("input", fpRender);
  $("wbmFpList").addEventListener("change", function (e) {
    var id = e.target && e.target.getAttribute("data-fid");
    if (id) { FP.sel[id] = e.target.checked; fpRender(); }
  });
  $("wbmFpOk").addEventListener("click", function () {
    var b = this, ids = Object.keys(FP.sel).filter(function (k) { return FP.sel[k]; });
    if (!ids.length) { return; }
    b.disabled = true; $("wbmFpMsg").className = "wbm-msg"; $("wbmFpMsg").textContent = "正在添加…";
    ensureSaved().then(function (d) {
      if (!d) { b.disabled = false; $("wbmFpMsg").textContent = "草稿没存上"; return; }
      return api("POST", "/api/mail/att/from_files", { draft: d.id, ids: ids }).then(function (r) {
        b.disabled = false;
        if (!r || !r.ok) { $("wbmFpMsg").className = "wbm-msg err"; $("wbmFpMsg").textContent = (r && r.msg) || "没加上"; return; }
        if (S.draft && S.draft.id === r.draft.id) { S.draft.atts = r.draft.atts; S.draft.rev = r.draft.rev; }
        renderAtts(); closeDlg("wbmFpMask"); loadDrafts();
      });
    });
  });

  /* 读信弹窗：回复 / 转发 / 让 Agent 起草 */
  function seedOpen(b, q, failText) {
    var m = S.cur;
    if (!m) { return; }
    b.disabled = true;
    api("GET", "/api/mail/draft/seed?" + q + "=" + m.id).then(function (r) {
      b.disabled = false;
      if (!r || !r.ok) { toast((r && r.msg) || failText, true); return; }
      if (r.att) { S.att = r.att; }
      var sd = r.seed;
      sd.id = "";
      showEditor(sd, b);
    });
  }
  $("wbmRdReply").addEventListener("click", function () { seedOpen(this, "reply_to", "没法回复"); });
  $("wbmRdFwd").addEventListener("click", function () { seedOpen(this, "forward", "没法转发"); });
  $("wbmRdDraft").addEventListener("click", function () {
    var m = S.cur;
    if (!m) { return; }
    if (!window.WBHandoff) { toast("交给 Agent 的弹窗还没加载好，稍等再点", true); return; }
    var call = "调用 mail.draft_save {\"reply_to\": \"" + m.id + "\", \"text\": \"回信正文\"} 存成草稿（只写回信本身，收件人、Re: 主题和原信引用工作台会自动加）";
    var tail = "。你不能发信：存好后告诉我要点，我在邮箱「草稿」里检查后自己点发送。";
    window.WBHandoff.open({
      plugin: "mail", from: this, title: "让 Agent 起草回信",
      objects: [{ type: "mail", id: m.id, name: (m.subject || "（无主题）").slice(0, 120),
        summary: ((m.from_name || m.from_addr || "") + " · " + m.account_name + " · " + fullTime(m.date)).slice(0, 500) }],
      text: "请帮我起草这封邮件的回复（中文，语气专业、简洁），" + call + tail,
      templates: [
        ["起草回复", "请帮我起草这封邮件的回复（中文，语气专业、简洁），" + call + tail],
        ["确认收到", "请起草一封简短回复：确认已收到、会尽快处理并给出时间，" + call + tail],
        ["婉拒", "请起草一封礼貌的婉拒回复，说明原因、留好余地，" + call + tail],
        ["英文回复", "请用英文起草这封邮件的回复，语气专业，" + call + tail]
      ],
      onDone: function (r) { toast("已交给 " + ((r && r.agent_name) || "Agent") + "，起草好会出现在「草稿」里"); }
    });
  });

  /* ---------- 账号 ---------- */
  function cmScopeText(a) {
    var sc = a.cm_scope || {}, n = (a.cm_addrs || []).length;
    if (!a.cm_all) { return "只收 " + (a.cm_address || a.user) + " 一个地址"; }
    if (sc.mode === "all") { return "显示服务下所有地址的邮件" + (n ? "（已收到 " + n + " 个地址）" : ""); }
    if (sc.mode === "user") { return "只显示登录用户名下的地址" + (n ? "（" + n + " 个）" : ""); }
    return "显示所有地址：下次同步生效";
  }
  function renderAccounts() {
    var box = $("wbmAcctList");
    $("wbmAcctN").textContent = S.accounts.length ? "共 " + S.accounts.length + " 个账号" : "";
    if (!S.accounts.length) {
      box.innerHTML = '<div class="wbm-empty big"><b>还没有邮箱账号</b><p class="wb-sub-pill">支持 Gmail（可以加多个）、QQ、163、126、腾讯企业邮、其他 IMAP 邮箱，以及自建的 cloud-mail。</p>' +
        '<button type="button" class="wbm-btn pri" data-act="add">添加邮箱</button></div>';
      return;
    }
    box.innerHTML = S.accounts.map(function (a) {
      var s = a.status || {}, err = a.enabled && s.error;
      return '<div class="wbm-card' + (err ? " err" : "") + (a.enabled ? "" : " off") + '" data-id="' + esc(a.id) + '">' +
        '<div class="wbm-card-h"><i class="wbm-dot lg" style="background:' + color(a.color) + '"></i>' +
        '<div class="wbm-card-t"><b title="' + WBC.escAttr(a.name) + '">' + pvMark(a.provider) + esc(shortName(a)) + '</b><span class="wbm-mute">' + esc(a.user) + " · " + esc(a.preset_label) +
          (a.provider_set ? " · 分组：" + esc(provOf(a.provider).label) + "（手动）" : "") + "</span></div>" +
        '<span class="wbm-auth' + (a.auth === "oauth" ? " g" : "") + (a.token === "reauth" ? " bad" : "") + '" title="认证方式">' +
          (a.auth === "oauth" ? ICO.g : "") + esc(a.auth === "oauth" ? (a.token === "reauth" ? "需重新登录" : "Google 登录") : (a.auth_label || "密码")) + "</span>" +
        '<label class="wbm-sw" title="启用 / 停用"><input type="checkbox" data-act="toggle"' + (a.enabled ? " checked" : "") + '><span></span></label></div>' +
        '<div class="wbm-card-s' + (err ? " err" : "") + '">' + esc(statusText(a)) + "</div>" +
        (err && guideFor(a) ? '<div class="wbm-guide">' + esc(guideFor(a)) + "</div>" : "") +
        '<div class="wbm-card-m wbm-mute">缓存 ' + ((a.count || {}).total || 0) + " 封 · 未读 " + ((a.count || {}).unread || 0) + " · 每 " + (a.interval || 5) + " 分钟同步" +
          (a.send ? "<br>" + esc(a.send.can_send ? "发信：" + a.send.label : "不能发信：" + (a.send.note || "")) : "") +
          (a.kind === "cloudmail" ? "<br>" + esc(cmScopeText(a)) : "") + "</div>" +
        (a.kind === "cloudmail" && a.cm_scope && a.cm_scope.note ? '<div class="wbm-guide">' + esc(a.cm_scope.note) + "</div>" : "") +
        '<div class="wbm-card-b"><button type="button" class="wbm-btn sm" data-act="sync"' + (s.running ? " disabled" : "") + ">" + ICO.sync + "<span>" + (s.running ? "同步中" : "立即同步") + "</span></button>" +
        (a.auth === "oauth" ? '<button type="button" class="wbm-btn sm' + (a.token === "reauth" ? " pri" : "") + '" data-act="relogin">重新登录</button>' : "") +
        (a.token === "reauth" ? "" : '<button type="button" class="wbm-btn sm" data-act="test">测试连接</button>') +
        '<button type="button" class="wbm-btn sm" data-act="edit">编辑</button>' +
        '<button type="button" class="wbm-btn sm danger" data-act="del">删除</button></div></div>';
    }).join("");
  }
  $("wbmAcctList").addEventListener("click", function (e) {
    var add = e.target.closest ? e.target.closest("[data-act=add]") : null;
    if (add) { editAccount(null, add); return; }
    var b = e.target.closest ? e.target.closest("button[data-act]") : null;
    var card = e.target.closest ? e.target.closest(".wbm-card") : null;
    if (!b || !card) { return; }
    var a = acctOf(card.getAttribute("data-id"));
    if (!a) { return; }
    var act = b.getAttribute("data-act");
    if (act === "sync") { syncNow(a.id, b); }
    else if (act === "test") { testSaved(a, b); }
    else if (act === "edit") { editAccount(a, b); }
    else if (act === "del") { confirmDel(a, b); }
    else if (act === "relogin") { googleLogin(a.id, b); }
  });
  $("wbmAcctList").addEventListener("change", function (e) {
    var t = e.target;
    if (!t || t.getAttribute("data-act") !== "toggle") { return; }
    var card = t.closest(".wbm-card"), a = acctOf(card.getAttribute("data-id"));
    if (!a) { return; }
    var body = accountBody(a);
    body.enabled = t.checked;
    api("POST", "/api/mail/account/save", body).then(function (r) {
      if (r && r.ok) { S.accounts = r.accounts; toast(t.checked ? "已启用" : "已停用，不再自动同步"); load(false, true); }
      else { t.checked = !t.checked; toast((r && r.msg) || "没改成", true); }
    });
  });
  $("wbmAdd").addEventListener("click", function () { editAccount(null, this); });
  $("wbmSyncAll").addEventListener("click", function () { syncNow("", this); });

  function accountBody(a) {
    var keys = ["id", "kind", "preset", "name", "color", "enabled", "interval", "fast", "notify", "user", "host", "port", "security", "base", "cm_address", "cm_all", "days", "max", "mark_read", "smtp_host", "smtp_port", "provider_set"];
    var o = {};
    keys.forEach(function (k) { if (a[k] !== undefined) { o[k] = a[k]; } });
    return o;
  }
  function syncNow(id, btn) {
    if (!S.accounts.length) { toast("还没有邮箱账号", true); return; }
    if (btn) { btn.disabled = true; }
    api("POST", "/api/mail/sync", id ? { id: id } : {}).then(function (r) {
      if (btn) { btn.disabled = false; }
      if (!r || !r.ok) { toast((r && r.msg) || "没能开始同步", true); return; }
      S.accounts = r.accounts || S.accounts;
      toast(r.started && r.started.length ? "开始同步…" : "已经在同步了");
      renderAlerts(); renderChips(); if (S.tab === "accounts") { renderAccounts(); }
      schedulePoll(true);
    });
  }
  function testSaved(a, btn) {
    btn.disabled = true; btn.textContent = "测试中…";
    api("POST", "/api/mail/account/test", { id: a.id }).then(function (r) {
      btn.disabled = false; btn.textContent = "测试连接";
      if (r && r.ok) { toast(r.msg + (r.warn ? "。" + r.warn : "")); } else { toast((r && r.msg) || "连接失败", true); }
    });
  }
  function confirmDel(a, btn) {
    $("wbmCfTitle").textContent = "删除邮箱账号"; $("wbmCfOk").textContent = "删除";   // 同一个确认窗也给删邮件 / 删草稿用
    $("wbmCfBody").innerHTML = "<p>删除「<b>" + esc(a.name) + "</b>」（" + esc(a.user) + "）？</p><p class=\"wbm-mute\">会同时删掉工作台里缓存的 " +
      ((a.count || {}).total || 0) + (a.auth === "oauth" ? " 封邮件和保存的 Google 令牌（同时去 Google 撤销这次授权）" : " 封邮件和保存的密码") +
      "；邮箱服务器上的邮件不受影响。</p>";
    $("wbmCfOk").onclick = function () {
      var ok = this;
      ok.disabled = true;
      api("POST", "/api/mail/account/delete", { id: a.id }).then(function (r) {
        ok.disabled = false;
        if (!r || !r.ok) { toast((r && r.msg) || "没删成", true); return; }
        closeDlg("wbmCfMask");
        S.accounts = r.accounts || [];
        if (S.acct === a.id) { S.acct = ""; }
        toast("已删除");
        load(false); renderAccounts();
      });
    };
    openDlg("wbmCfMask", btn);
  }

  /* ---------- 用 Google 登录 ---------- */
  function googleBox() {
    if (!S.google.configured) {
      return '<p><b>还没设置 Google OAuth 客户端</b></p><p class="wbm-mute">用 Google 登录要先在 Google Cloud 建一个你自己的 OAuth 客户端，' +
        '把客户端 ID 和密钥填到邮箱「设置」里（一次就好，之后多个 Gmail 都能直接登录）。没设置前可以先用「应用专用密码」。</p>' +
        '<div class="wbm-gbox-b"><button type="button" class="wbm-btn pri" data-act="gwizard">打开配置向导（约 10 分钟）</button>' +
        '<button type="button" class="wbm-btn" data-act="gsetup">已有客户端，去设置</button></div>';
    }
    return '<p>点下面的按钮会弹出 Google 登录窗口，选要接入的 Gmail 账号并同意「读取 Gmail 邮件」。登录成功后自动添加并开始同步。</p>' +
      '<p class="wbm-mute">可以接多个 Gmail：每个账号各登录一次。第一次会看到「Google 未验证此应用」，点「高级 → 继续」即可（这是你自己的客户端）。</p>';
  }
  $("wbmAcForm").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-act=gsetup]") : null;
    if (b) { closeDlg("wbmAcMask"); setTimeout(function () { openSettings(b); }, 120); return; }
    var w = e.target.closest ? e.target.closest("[data-act=gwizard]") : null;
    if (w) { closeDlg("wbmAcMask"); setTimeout(function () { openWizard(0, w, false); }, 120); }
  });
  function googleLogin(aid, btn) {
    var w = null;
    try { w = window.open("", "wbmOauth", "width=520,height=680,menubar=no,toolbar=no"); } catch (e) { w = null; }
    if (w) {
      try { w.document.title = "正在打开 Google 登录…"; w.document.body.innerHTML = '<p style="font:15px system-ui;padding:24px;color:#64748b">正在打开 Google 登录…</p>'; } catch (e2) {}
    }
    if (btn) { btn.disabled = true; }
    api("POST", "/api/mail/oauth/start", { account: aid || "", mode: w ? "popup" : "page" }).then(function (r) {
      if (btn) { btn.disabled = false; }
      if (!r || !r.ok || !r.url) {
        if (w) { try { w.close(); } catch (e3) {} }
        toast((r && r.msg) || "没能开始 Google 登录", true);
        if (r && r.need_setup) { openSettings(btn); }
        return;
      }
      S.oauthWait = true;
      if (w && !w.closed) { w.location.href = r.url; try { w.focus(); } catch (e4) {} }
      else { try { window.top.location.href = r.url; } catch (e5) { location.href = r.url; } }   // 在播放器外壳的 iframe 里：整页跳（Google 不让被嵌）
    });
  }
  function onOauth(d) {
    if (!d || d.type !== "wbm-oauth") { return; }
    var key = (d.ok ? "1" : "0") + (d.id || "") + (d.msg || "");
    if (S.oauthLast === key && Date.now() - (S.oauthAt || 0) < 3000) { return; }   // postMessage 和 BroadcastChannel 各来一次
    S.oauthLast = key; S.oauthAt = Date.now(); S.oauthWait = false;
    toast(d.msg || (d.ok ? "Google 登录成功" : "Google 登录没成功"), !d.ok);
    if (d.ok) {
      if ($("wbmAcMask").classList.contains("open")) { closeDlg("wbmAcMask"); }
      S.editing = null;
      if (S.tab !== "accounts") { setTab("accounts"); }
      loadAccounts().then(function () { renderAccounts(); load(false, true); schedulePoll(true); });
    }
  }
  window.addEventListener("message", function (e) {
    if (e.origin !== location.origin || !e.data || typeof e.data !== "object") { return; }
    onOauth(e.data);
  });
  try { var bc = new BroadcastChannel("wbm-oauth"); bc.onmessage = function (e) { onOauth(e.data); }; } catch (e) {}

  /* ---------- 账号表单 ---------- */
  function field(label, html, hint) {
    return '<label class="wbm-field"><span>' + label + "</span>" + html + (hint ? "<small>" + hint + "</small>" : "") + "</label>";
  }
  function inp(id, v, attrs) { return '<input id="' + id + '" value="' + WBC.escAttr(v == null ? "" : v) + '" ' + (attrs || "") + ">"; }
  function provOptions(a) {
    var cur = a ? (a.provider_set || "") : "", auto = a ? provOf(a.provider_auto || a.provider) : null;
    var h = '<option value=""' + (cur ? "" : " selected") + ">自动" + (auto ? "（识别为 " + esc(auto.label) + "）" : "（按服务器识别）") + "</option>";
    S.providers.forEach(function (p) {
      h += '<option value="' + esc(p.id) + '"' + (cur === p.id ? " selected" : "") + ">" + esc(p.label) + "</option>";
    });
    return h;
  }
  function buildForm(a) {
    var isNew = !a, kind = a ? a.kind : "imap", preset = a ? a.preset : "gmail";
    var opts = S.presets.map(function (p) {
      var dis = (p.unsupported || (!isNew && p.kind !== kind)) ? " disabled" : "";
      return '<option value="' + esc(p.id) + '"' + (p.id === preset ? " selected" : "") + dis + ">" + esc(p.label) + "</option>";
    }).join("");
    var cols = S.palette.map(function (c) {
      return '<button type="button" class="wbm-col' + ((a ? a.color : S.palette[S.accounts.length % S.palette.length]) === c ? " on" : "") + '" data-c="' + c + '" style="background:' + c + '" aria-label="颜色 ' + c + '"></button>';
    }).join("");
    var nm = a ? (a.notify || "code") : "code";
    var nopts = [["code", "只推验证码（推荐）"], ["all", "全部新邮件"], ["off", "不推"]].map(function (x) {
      return '<option value="' + x[0] + '"' + (nm === x[0] ? " selected" : "") + ">" + x[1] + "</option>";
    }).join("");
    var oa = !!(a && a.auth === "oauth");
    var h = field("邮箱类型", '<select id="wbmFPreset"' + (isNew ? "" : " disabled") + ">" + opts + "</select>") +
      (isNew ? '<div class="wbm-way" id="wbmFWay" role="radiogroup" aria-label="Gmail 登录方式">' +
        '<button type="button" role="radio" data-way="google">' + ICO.g + '<span><b>用 Google 登录</b><small>推荐：不用开两步验证、不用生成密码</small></span></button>' +
        '<button type="button" role="radio" data-way="password"><span><b>应用专用密码</b><small>16 位密码，在 Google 账号里生成</small></span></button></div>' +
        '<div class="wbm-gbox" id="wbmFG"></div>' : "") +
      (oa ? '<div class="wbm-gbox"><p>' + ICO.g + ' 这个账号用 <b>Google 登录</b>（' + esc(a.user) + '），没有密码。</p>' +
        '<p class="wbm-mute">' + (a.token === "reauth" ? "Google 登录已失效，点下面重新登录。" : "令牌正常。换了 Google 密码或撤销过授权时，点「重新登录」。") + '</p>' +
        '<button type="button" class="wbm-btn' + (a.token === "reauth" ? " pri" : "") + '" id="wbmFRelogin">重新登录</button></div>' : "") +
      '<div id="wbmFPwWrap">' +
      '<div class="wbm-guide" id="wbmFGuide"></div>' +
      '<div id="wbmFCm">' + field("cloud-mail 网址", inp("wbmFBase", a && a.base, 'type="url" placeholder="https://mail.example.com" inputmode="url"'), "你部署 cloud-mail 的网页地址") + "</div>" +
      '<div id="wbmFLogin"' + (oa ? " hidden" : "") + '>' +
      field('<span id="wbmFUserL">邮箱地址</span>', inp("wbmFUser", a && a.user, 'type="email" placeholder="name@gmail.com" autocomplete="off" inputmode="email"')) +
      field('<span id="wbmFPwL">密码</span>', inp("wbmFPw", "", 'type="password" autocomplete="new-password" placeholder="' + (a && a.has_secret ? "已设置，留空 = 不改" : "") + '"')) + "</div>" +
      '<div id="wbmFCm2"><label class="wbm-check"><input type="checkbox" id="wbmFAll"' + (!a || a.cm_all ? " checked" : "") + '> 显示该服务下所有地址的邮件 ' +
        '<small>（要 cloud-mail 管理员账号或「全部邮件」权限；没有权限时只显示这个用户名下的地址，并会提示）</small></label>' +
        field('<span id="wbmFAddrL">收取的邮箱地址（可空）</span>', inp("wbmFAddr", a && a.cm_address, 'type="email" placeholder="留空 = 登录邮箱"'), '<span id="wbmFAddrH"></span>') + "</div>" +
      '<div id="wbmFCustom" class="wbm-row3">' + field("IMAP 服务器", inp("wbmFHost", a && a.host, 'placeholder="imap.example.com"')) +
      field("端口", inp("wbmFPort", a && a.port || 993, 'type="number" min="1" max="65535" inputmode="numeric"')) +
      field("加密", '<select id="wbmFSec"><option value="ssl">SSL/TLS</option><option value="starttls"' + (a && a.security === "starttls" ? " selected" : "") + ">STARTTLS</option></select>") + "</div>" +
      '<div id="wbmFSmtp" class="wbm-row2">' + field("发信服务器（SMTP，可空）", inp("wbmFSmtpH", a && a.smtp_host, 'placeholder="留空自动，如 smtp.example.com" spellcheck="false"'), "回信用；留空按服务商自动选") +
      field("发信端口", inp("wbmFSmtpP", a && a.smtp_port ? a.smtp_port : "", 'type="number" min="1" max="65535" inputmode="numeric" placeholder="465"'), "465 = SSL，587 = STARTTLS") + "</div>" +
      field("显示名", inp("wbmFName", a && a.name, 'maxlength="20" placeholder="如：Gmail 工作"'), "列表和筛选里显示，用来区分多个账号") +
      field("分组", '<select id="wbmFProv">' + provOptions(a) + "</select>", "收件箱按邮箱类型筛选时归到哪一组；一般选「自动」") +
      '<div class="wbm-field"><span>颜色</span><div class="wbm-cols" id="wbmFCols">' + cols + "</div></div>" +
      field("新邮件推到手机", '<select id="wbmFNotify">' + nopts + "</select>",
        "只推验证码：识别到验证码才推，通知标题直接显示码。要先在系统设置「手机通知」里开启设备，「邮件」开关打开") +
      '<div class="wbm-row3">' + field("同步间隔", '<select id="wbmFIv"></select>', '<span id="wbmFIvH"></span>') +
      field("首次拉最近（天）", inp("wbmFDays", a ? a.days : 30, 'type="number" min="1" max="365" inputmode="numeric"')) +
      field("最多缓存（封）", inp("wbmFMax", a ? a.max : 500, 'type="number" min="10" max="2000" inputmode="numeric"')) + "</div>" +
      '<label class="wbm-check" id="wbmFMarkL"><input type="checkbox" id="wbmFMark"' + (a && a.mark_read ? " checked" : "") + "> 打开邮件时在服务器上也标为已读（默认只在工作台里标）</label>" +
      '<label class="wbm-check"><input type="checkbox" id="wbmFOn"' + (!a || a.enabled ? " checked" : "") + "> 启用（后台自动同步）</label></div>";
    $("wbmAcForm").innerHTML = h;
    if (oa) { $("wbmFGuide").hidden = true; $("wbmFRelogin").addEventListener("click", function () { googleLogin(a.id, this); }); }
    if (isNew) {
      S.gmailWay = S.google.configured ? "google" : "password";
      $("wbmFWay").addEventListener("click", function (e) {
        var b = e.target.closest ? e.target.closest("button[data-way]") : null;
        if (!b) { return; }
        S.gmailWay = b.getAttribute("data-way");
        formPreset(false);
      });
    }
    $("wbmFCols").addEventListener("click", function (e) {
      var b = e.target.closest ? e.target.closest(".wbm-col") : null;
      if (!b) { return; }
      var all = this.querySelectorAll(".wbm-col");
      for (var i = 0; i < all.length; i++) { all[i].className = "wbm-col" + (all[i] === b ? " on" : ""); }
    });
    $("wbmFPreset").addEventListener("change", function () { formPreset(true); });
    $("wbmFAll").addEventListener("change", cmAllHint);
    $("wbmFUser").addEventListener("blur", function () {
      if (!isNew) { return; }
      var dom = (this.value.split("@")[1] || "").toLowerCase(), map = { "gmail.com": "gmail", "googlemail.com": "gmail", "qq.com": "qq", "foxmail.com": "qq", "163.com": "163", "126.com": "126", "yeah.net": "126" };
      var cur = $("wbmFPreset").value;
      if (map[dom] && cur !== "cloudmail" && cur !== map[dom] && cur !== "custom") { $("wbmFPreset").value = map[dom]; formPreset(false); }
      if (/^(outlook|hotmail|live|msn)\./.test(dom)) { say(presetOf("outlook") ? presetOf("outlook").help : "Outlook 个人邮箱不支持", true); }
    });
    formPreset(false);
  }
  function ivOptions(cm) {   // cloud-mail 多 15 秒 / 30 秒 / 1 分钟（值 s15 …）；IMAP 只有分钟档（2026-12-05）
    var a = S.editing, cur = "";
    var sel = $("wbmFIv"), prev = sel.getAttribute("data-v");
    if (prev) { cur = prev; }
    else if (a) { cur = (a.kind === "cloudmail" && a.fast) ? "s" + a.fast : String(a.interval || 5); }
    else { cur = cm ? "s" + (S.fastChoices[0] || 15) : "5"; }
    if (!cm && cur.charAt(0) === "s") { cur = "5"; }
    if (cm && !a && sel.getAttribute("data-kind") === "imap" && cur === "5") { cur = "s" + (S.fastChoices[0] || 15); }
    var h = "";
    if (cm) {
      S.fastChoices.forEach(function (n) {
        h += '<option value="s' + n + '"' + (cur === "s" + n ? " selected" : "") + ">" + (n < 60 ? n + " 秒" : (n / 60) + " 分钟") + "</option>";
      });
    }
    S.intervals.forEach(function (n) {
      h += '<option value="' + n + '"' + (cur === String(n) ? " selected" : "") + ">" + (n < 60 ? n + " 分钟" : (n / 60) + " 小时") + "</option>";
    });
    sel.innerHTML = h;
    sel.setAttribute("data-kind", cm ? "cloudmail" : "imap");
    sel.removeAttribute("data-v");
    $("wbmFIvH").textContent = cm ? "cloud-mail 默认 15 秒" : "要马上收信点「立即同步」";
  }
  function formPreset(changed) {
    var id = $("wbmFPreset").value, p = presetOf(id) || {}, cm = id === "cloudmail";
    if ($("wbmFIv").options.length) { $("wbmFIv").setAttribute("data-v", $("wbmFIv").value); }
    ivOptions(cm);
    var way = $("wbmFWay"), g = way && id === "gmail" && S.gmailWay === "google";
    if (way) {
      way.hidden = id !== "gmail";
      var bs = way.querySelectorAll("button[data-way]");
      for (var i = 0; i < bs.length; i++) {
        var on = bs[i].getAttribute("data-way") === (g ? "google" : "password");
        bs[i].className = on ? "on" : ""; bs[i].setAttribute("aria-checked", on ? "true" : "false");
      }
      $("wbmFG").hidden = !g;
      if (g) { $("wbmFG").innerHTML = googleBox(); }
      $("wbmFPwWrap").hidden = !!g;
      $("wbmAcTest").hidden = !!g;
      $("wbmAcSave").innerHTML = g ? ICO.g + "<span>用 Google 登录</span>" : "保存";
      $("wbmAcSave").className = "wbm-btn pri" + (g ? " wbm-gbtn" : "");
      $("wbmAcSave").disabled = !!(g && !S.google.configured);
    }
    $("wbmFGuide").textContent = p.help || "";
    $("wbmFCm").hidden = !cm; $("wbmFCm2").hidden = !cm;
    if (cm) { cmAllHint(); }
    $("wbmFCustom").hidden = id !== "custom";
    $("wbmFMarkL").hidden = cm;
    $("wbmFSmtp").hidden = cm || !!(S.editing && S.editing.auth === "oauth");
    $("wbmFUserL").textContent = cm ? "cloud-mail 登录邮箱" : (id === "exmail" || id === "custom" ? "邮箱地址 / 用户名" : "邮箱地址");
    $("wbmFPwL").textContent = p.pw_label || "密码";
    $("wbmFUser").placeholder = { gmail: "name@gmail.com", qq: "123456@qq.com", "163": "name@163.com", "126": "name@126.com" }[id] || "name@example.com";
    if (changed && id === "custom" && !$("wbmFPort").value) { $("wbmFPort").value = 993; }
    say("");
  }
  function cmAllHint() {
    var on = $("wbmFAll").checked;
    $("wbmFAddrL").textContent = on ? "默认发件地址（可空）" : "收取的邮箱地址（可空）";
    $("wbmFAddrH").textContent = on ? "新写的信用它发；回信 / 转发默认用原邮件的收件地址（要在登录用户名下）" : "cloud-mail 用户名下有多个地址时，填要收的那个";
  }
  function say(t, err) { var m = $("wbmAcMsg"); m.textContent = t || ""; m.className = "wbm-msg" + (err ? " err" : ""); }
  function formBody() {
    var id = $("wbmFPreset").value, cm = id === "cloudmail";
    var col = $("wbmFCols").querySelector(".wbm-col.on");
    var o = { kind: cm ? "cloudmail" : "imap", preset: id, name: $("wbmFName").value.trim(), color: col ? col.getAttribute("data-c") : "",
      user: $("wbmFUser").value.trim(), password: $("wbmFPw").value, days: +$("wbmFDays").value, notify: $("wbmFNotify").value,
      max: +$("wbmFMax").value, enabled: $("wbmFOn").checked, mark_read: !cm && $("wbmFMark").checked,
      provider_set: $("wbmFProv") ? $("wbmFProv").value : "" };
    var iv = $("wbmFIv").value;
    if (iv.charAt(0) === "s") { o.fast = +iv.slice(1); o.interval = (S.editing && S.editing.interval) || 5; }
    else { o.interval = +iv; if (cm) { o.fast = 0; } }
    if (cm) { o.base = $("wbmFBase").value.trim(); o.cm_address = $("wbmFAddr").value.trim(); o.cm_all = $("wbmFAll").checked; }
    if (id === "custom") { o.host = $("wbmFHost").value.trim(); o.port = +$("wbmFPort").value; o.security = $("wbmFSec").value; }
    if (!cm && !(S.editing && S.editing.auth === "oauth")) { o.smtp_host = $("wbmFSmtpH").value.trim(); o.smtp_port = +$("wbmFSmtpP").value || 0; }
    if (S.editing) { o.id = S.editing.id; }
    return o;
  }
  function editAccount(a, from) {
    S.editing = a || null;
    $("wbmAcTitle").textContent = a ? "编辑「" + a.name + "」" : "添加邮箱";
    $("wbmAcTest").hidden = !!(a && a.auth === "oauth"); $("wbmAcSave").innerHTML = "保存"; $("wbmAcSave").className = "wbm-btn pri"; $("wbmAcSave").disabled = false;
    var show = function () { buildForm(a); say(""); openDlg("wbmAcMask", from); setTimeout(function () { try { (a || S.gmailWay === "google" ? $("wbmFName") : $("wbmFUser")).focus(); } catch (e) {} }, 80); };
    if (!S.presets.length) { loadAccounts().then(show); } else { show(); }
  }
  $("wbmAcTest").addEventListener("click", function () {
    var b = this, body = formBody();
    if (!body.user) { say("先填邮箱地址", true); return; }
    if (!body.password && !(S.editing && S.editing.has_secret)) { say("先填密码 / 授权码", true); return; }
    b.disabled = true; say("正在连接…");
    api("POST", "/api/mail/account/test", body).then(function (r) {
      b.disabled = false;
      if (r && r.ok) { say("✓ " + r.msg + (r.warn ? "。⚠ " + r.warn : "")); } else { say((r && r.msg) || "连接失败", true); }
    });
  });
  $("wbmAcSave").addEventListener("click", function () {
    if ($("wbmFWay") && !$("wbmFWay").hidden && S.gmailWay === "google") { googleLogin("", this); return; }
    var b = this, body = formBody();
    if (!body.user) { say("先填邮箱地址", true); return; }
    if (!S.editing && !body.password) { say("先填密码 / 授权码", true); return; }
    b.disabled = true; say("正在保存…");
    api("POST", "/api/mail/account/save", body).then(function (r) {
      b.disabled = false;
      if (!r || !r.ok) { say((r && r.msg) || "没保存成", true); return; }
      $("wbmFPw").value = "";
      S.accounts = r.accounts || S.accounts;
      closeDlg("wbmAcMask");
      toast(S.editing ? "已保存" : "已添加，正在同步最近的邮件…");
      S.editing = null;
      load(false, true); renderAccounts(); schedulePoll(true);
    });
  });

  /* ---------- 设置 ---------- */
  function loadAccounts() {
    return api("GET", "/api/mail/accounts").then(function (r) {
      if (r && r.ok) {
        S.presets = r.presets || []; S.intervals = r.intervals || [5]; S.fastChoices = r.fast_choices || [15, 30, 60]; S.palette = r.palette || []; S.settings = r.settings || {};
        S.accounts = r.accounts || S.accounts; S.cacheBytes = r.cache_bytes || 0; S.google = r.google || {};
        if (r.providers) { S.providers = r.providers; }
      }
      return r;
    });
  }
  function renderGoogle() {
    var g = S.google || {};
    $("wbmGState").className = "wbm-gstate" + (g.configured ? " ok" : "");
    $("wbmGState").textContent = g.configured ? "已设置" : (g.client_id || g.has_secret ? "没填完" : "未设置");
    $("wbmGId").value = g.client_id || "";
    $("wbmGSec").value = "";
    $("wbmGSec").placeholder = g.has_secret ? "已设置，留空 = 不改" : "GOCSPX-…";
    $("wbmGUri").value = g.redirect_uri || "（推不出当前地址）";
    $("wbmGWarn").textContent = g.warn || ""; $("wbmGWarn").hidden = !g.warn;
    $("wbmGClear").hidden = !(g.client_id || g.has_secret);
    $("wbmGClear").textContent = "清除客户端设置"; S.gClear = false;
  }
  function openSettings(from) {
    loadAccounts().then(function () {
      $("wbmStAgent").checked = !!S.settings.agent_read;
      $("wbmStCache").value = S.settings.cache_mb || 512;
      $("wbmStInfo").textContent = "本地缓存已用约 " + human(S.cacheBytes || 0) + "（按存下的文字估算）。";
      $("wbmStMsg").textContent = ""; $("wbmStMsg").className = "wbm-msg";
      renderGoogle();
      openDlg("wbmStMask", from);
    });
  }
  $("wbmSetBtn").addEventListener("click", function () { openSettings(this); });
  function copyFrom(input, b) {
    var v = input.value;
    var done = function () { b.textContent = "已复制"; b.classList.add("ok"); setTimeout(function () { b.textContent = "复制"; b.classList.remove("ok"); }, 1500); };
    var old = function () { try { input.focus(); input.select(); input.setSelectionRange(0, v.length); document.execCommand("copy"); } catch (e) {} done(); };
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      navigator.clipboard.writeText(v).then(done, old);
    } else { old(); }
  }
  $("wbmGCopy").addEventListener("click", function () { copyFrom($("wbmGUri"), this); });
  $("wbmGWizard").addEventListener("click", function () { var b = this; closeDlg("wbmStMask"); setTimeout(function () { openWizard(-1, b, false); }, 120); });
  $("wbmGCheck").addEventListener("click", function () { var b = this; closeDlg("wbmStMask"); setTimeout(function () { openWizard(4, b, true); }, 120); });
  $("wbmGClear").addEventListener("click", function () {
    var b = this;
    if (!S.gClear) { S.gClear = true; b.textContent = "再点一次确认清除"; return; }
    b.disabled = true;
    api("POST", "/api/mail/settings", { google_clear: true }).then(function (r) {
      b.disabled = false;
      if (!r || !r.ok) { $("wbmStMsg").textContent = (r && r.msg) || "没清除成"; $("wbmStMsg").className = "wbm-msg err"; return; }
      S.google = r.google || {}; renderGoogle(); toast("已清除 Google 客户端设置（已登录的 Gmail 会在令牌过期后停止同步）");
    });
  });
  $("wbmStSave").addEventListener("click", function () {
    var b = this, body = { agent_read: $("wbmStAgent").checked, cache_mb: +$("wbmStCache").value };
    var gid = $("wbmGId").value.trim(), gsec = $("wbmGSec").value.trim();
    if (gid !== ((S.google || {}).client_id || "")) { body.google_client_id = gid; }
    if (gsec) { body.google_client_secret = gsec; }
    b.disabled = true;
    api("POST", "/api/mail/settings", body).then(function (r) {
      b.disabled = false;
      if (!r || !r.ok) { $("wbmStMsg").textContent = (r && r.msg) || "没保存成"; $("wbmStMsg").className = "wbm-msg err"; return; }
      $("wbmGSec").value = "";
      S.settings = r.settings; S.google = r.google || S.google; closeDlg("wbmStMask"); toast("已保存");
    });
  });


  /* ---------- Google 登录配置向导 ---------- */
  var WZ = [
    { k: "project", n: "新建项目", short: "项目" },
    { k: "branding", n: "品牌", short: "品牌" },
    { k: "audience", n: "受众群体", short: "受众" },
    { k: "client", n: "客户端", short: "客户端" },
    { k: "fill", n: "填 ID 和密钥", short: "填写" }
  ];
  var LV = { ok: ["✓", "通过"], warn: ["!", "提醒"], bad: ["✕", "要改"], info: ["i", "说明"] };
  function wzv() { return (S.google && S.google.wizard) || {}; }
  function wzName() { var w = wzv(); return w.app_name || w.default_app_name || "我的工作台"; }
  function cpRow(label, value, hint, warn) {
    var v = value || "";
    return '<div class="wbm-cp"><span class="wbm-cp-l">' + label + "</span>" +
      (value === null ? "" : v ? '<div class="wbm-copy"><input readonly value="' + WBC.escAttr(v) + '" aria-label="' + WBC.escAttr(label.replace(/<[^>]+>/g, "")) + '" spellcheck="false">' +
        '<button type="button" class="wbm-btn sm" data-copy>复制</button></div>' : '<div class="wbm-cp-none">（算不出来，看下面的提示）</div>') +
      (warn ? '<p class="wbm-warn">' + esc(warn) + "</p>" : "") +
      (hint ? "<small>" + hint + "</small>" : "") + "</div>";
  }
  function goBtn(key, text) {
    var u = (wzv().console || {})[key] || "";
    if (!/^https:\/\/console\.cloud\.google\.com\//.test(u)) { return ""; }
    return '<a class="wbm-btn pri wbm-wz-go" href="' + WBC.escAttr(u) + '" target="_blank" rel="noopener noreferrer">' + esc(text) +
      ' <span aria-hidden="true">↗</span></a>';
  }
  function wzAddrWarn() {
    var w = wzv();
    return w.public_ok ? "" : '<div class="wbm-wz-alert"><b>先看这条：</b>' + esc(w.public_warn || "当前不是 https 公网地址") +
      '<br><small>下面生成的链接都按当前地址算，用 https 公网域名重新打开工作台后再走一遍向导，值会自动变对。</small></div>';
  }
  function wzStep(i) {
    var w = wzv(), h = "";
    if (i === 0) {
      h = '<p class="wbm-wz-lead">在 Google Cloud 新建一个项目，用来放你自己的「用 Google 登录」客户端。全程免费，不用绑卡。</p>' + wzAddrWarn() +
        goBtn("project", "打开 Google Cloud · 新建项目") +
        '<ol class="wbm-wz-ol"><li>用你自己的 Google 账号登录 Google Cloud（第一次会让你同意服务条款）。</li>' +
        "<li>项目名称随便起，可以用下面这个；「位置」保持「无组织」。点<b>创建</b>，等右上角通知说创建好了。</li>" +
        "<li>确认页面顶部的项目选择器里选中的是这个新项目，再点「下一步」。</li></ol>" +
        cpRow("项目名称（建议）", wzName()) +
        '<p class="wbm-wz-note">已经有项目也可以直接用：在顶部项目选择器里选中它，跳过这一步。<b>不需要</b>启用 Gmail API（工作台收信走 IMAP）。</p>';
    } else if (i === 1) {
      h = '<p class="wbm-wz-lead">「品牌」决定 Gmail 登录时看到的名字和链接。下面的值都按你现在打开工作台的地址算好了，逐个复制过去。</p>' + wzAddrWarn() +
        '<div class="wbm-wz-own"><b>你的公开页</b><small>首页、隐私政策、服务条款三页免登录可看，上面显示这里填的应用名和联系邮箱（不填就用通用文字）。</small>' +
        '<div class="wbm-row2">' +
        '<label class="wbm-field"><span>应用名</span><input id="wbmWzName" maxlength="40" value="' + WBC.escAttr(w.app_name || "") + '" placeholder="' + WBC.escAttr(w.default_app_name || "自部署工作台") + '"></label>' +
        '<label class="wbm-field"><span>联系邮箱（可空）</span><input id="wbmWzMail" type="email" inputmode="email" maxlength="254" value="' + WBC.escAttr(w.contact_email || "") + '" placeholder="you@gmail.com"></label></div>' +
        '<div class="wbm-wz-own-b"><button type="button" class="wbm-btn sm" id="wbmWzPubSave">保存</button>' +
        (w.privacy_url ? '<a class="wbm-btn sm" href="/privacy" target="_blank" rel="noopener">预览隐私政策页 ↗</a>' : "") + "</div></div>" +
        goBtn("branding", "打开 Google Cloud · 品牌") +
        '<p class="wbm-wz-note">新项目第一次进来会出现「开始」向导：应用信息填应用名和支持邮箱，受众群体选<b>外部</b>，联系信息填你的邮箱，同意政策后创建；然后回到「品牌」页补下面的链接。</p>' +
        cpRow("应用名称", wzName(), "Gmail 登录时显示的名字") +
        cpRow("用户支持电子邮件", null, "在下拉里选你自己的 Google 账号邮箱（只能选你自己或你管理的群组），不用复制") +
        cpRow("应用首页", w.home_url) +
        cpRow("应用隐私权政策链接", w.privacy_url) +
        cpRow("应用服务条款链接", w.terms_url) +
        cpRow("已获授权的网域", w.domain, "点「添加网域」填这个（顶级可注册域，不带 https:// 和子域名）。漏了这一项，「发布应用」按钮会是灰的", w.domain_warn) +
        cpRow("开发者联系信息（电子邮件地址）", w.contact_email || null, w.contact_email ? "" : "填你的邮箱（上面「联系邮箱」填了这里就能复制）") +
        '<p class="wbm-wz-note"><b>「应用徽标」不要上传</b>：一传就会触发 Google 品牌审核，要等好几天。填完点页面底部的<b>保存</b>。</p>';
    } else if (i === 2) {
      h = '<p class="wbm-wz-lead">把应用设成「外部」并发布成「正式版」，这样多个 Gmail 都能登录，令牌也不会 7 天就失效。</p>' +
        goBtn("audience", "打开 Google Cloud · 受众群体") +
        '<ol class="wbm-wz-ol"><li>「用户类型」要是<b>外部（External）</b>。是「内部」的话点「改为外部」——内部只能登录同一个 Google Workspace 组织里的账号。</li>' +
        "<li>「发布状态」下点<b>发布应用（Publish app）</b>，在弹出的确认里点<b>确认</b>，状态变成<b>正式版（In production）</b>。</li>" +
        "<li>页面可能提示「需要验证」：不到 100 个用户不用理它，直接用就行（登录时会看到「Google 未验证此应用」，点「高级 → 前往」）。</li></ol>" +
        '<div class="wbm-wz-tips"><p><b>「发布应用」按钮是灰的？</b>把鼠标停在按钮上，会提示缺什么。通常是第②步的<b>首页 / 隐私政策链接</b>没填，或网域<b>' +
        esc(w.domain || "（你的域名）") + "</b> 没加进「已获授权的网域」。补好、保存，再回来刷新这一页。</p>" +
        "<p><b>不要停在「测试」状态</b>：测试状态下 Google 给的令牌 <b>7 天就失效</b>，每周都得重新登录；而且只有列在「测试用户」里的账号能登。</p>" +
        "<p><b>不要上传应用徽标</b>：一传就会触发品牌审核，审核期间没法正常用。已经传了就删掉。</p></div>";
    } else if (i === 3) {
      h = '<p class="wbm-wz-lead">创建一个「Web 应用」类型的 OAuth 客户端，把下面的重定向 URI 原样填进去。</p>' + wzAddrWarn() +
        goBtn("client", "打开 Google Cloud · 创建客户端") +
        '<ol class="wbm-wz-ol"><li>「应用类型」选 <b>Web 应用（Web application）</b>，名称随便（如「工作台」）。</li>' +
        "<li>「已获授权的 JavaScript 来源」<b>留空</b>，不用加。</li>" +
        "<li>「已获授权的重定向 URI」点<b>添加 URI</b>，粘贴下面这个地址（一个字都不能差，不要多斜杠）。</li>" +
        "<li>如果看到「AI 赋能的智能体」之类的选项，<b>不用勾</b>。</li>" +
        "<li>点<b>创建</b>。弹窗里会显示「客户端 ID」和「客户端密钥」：先别关，下一步把它们复制过来（密钥只显示这一次，可以点「下载 JSON」留一份）。</li></ol>" +
        cpRow("已获授权的重定向 URI", w.redirect_uri, "改了地址（换域名）要回来再加一条新的");
    } else {
      var g = S.google || {};
      h = '<p class="wbm-wz-lead">把刚才创建的客户端 ID 和密钥填到这里，保存后点「检查配置」，每一项都会给结论和修复办法。</p>' +
        '<label class="wbm-field"><span>客户端 ID</span><input id="wbmWzId" autocomplete="off" spellcheck="false" maxlength="200" placeholder="1234567890-xxxx.apps.googleusercontent.com" value="' + WBC.escAttr(g.client_id || "") + '"></label>' +
        '<label class="wbm-field"><span>客户端密钥</span><input id="wbmWzSec" type="password" autocomplete="new-password" spellcheck="false" maxlength="200" placeholder="' +
          (g.has_secret ? "已设置，留空 = 不改" : "GOCSPX-…") + '"></label>' +
        '<p class="wbm-wz-note">密钥只存在服务器的密钥文件里（权限 600），页面和接口都不回显，检查时也不会发回浏览器。</p>' +
        '<div class="wbm-wz-own-b"><button type="button" class="wbm-btn pri" id="wbmWzSave">保存</button>' +
        '<button type="button" class="wbm-btn" id="wbmWzCheck">检查配置</button></div>' +
        '<div class="wbm-ck" id="wbmWzCk"></div>';
    }
    return h;
  }
  function renderCheck(r) {
    var box = $("wbmWzCk");
    if (!box) { return; }
    if (!r) { box.innerHTML = '<div class="wbm-ck-run">正在检查…（最多十几秒）</div>'; return; }
    var nbad = 0;
    var h = (r.items || []).map(function (it) {
      var lv = LV[it.level] ? it.level : "info";
      if (lv === "bad") { nbad++; }
      return '<li class="wbm-ck-i ' + lv + '"><span class="wbm-ck-ic" aria-label="' + LV[lv][1] + '">' + LV[lv][0] + "</span>" +
        '<div class="wbm-ck-t"><b>' + esc(it.title) + "</b><span>" + esc(it.msg) + "</span>" + (it.fix ? "<small>" + esc(it.fix) + "</small>" : "") + "</div></li>";
    }).join("");
    box.innerHTML = '<div class="wbm-ck-sum ' + (nbad ? "bad" : "ok") + '">' + esc(r.summary || "") + "</div><ul class=\"wbm-ck-l\">" + h + "</ul>" +
      (r.ok && (S.google || {}).configured ? '<button type="button" class="wbm-btn pri" id="wbmWzAdd">去添加 Gmail</button>' : "");
  }
  function runCheck() {
    var b = $("wbmWzCheck");
    if (b) { b.disabled = true; }
    renderCheck(null);
    return api("POST", "/api/mail/oauth/check", {}).then(function (r) {
      if (b) { b.disabled = false; }
      if (!r || !r.ok) { $("wbmWzCk").innerHTML = '<div class="wbm-ck-sum bad">' + esc((r && r.msg) || "检查没做成") + "</div>"; return; }
      if (r.google) { S.google = r.google; }
      S.wzCheck = r.check;
      renderCheck(r.check);
    });
  }
  function wzSay(t, err) { var m = $("wbmWzMsg"); m.textContent = t || ""; m.className = "wbm-msg" + (err ? " err" : ""); }
  function renderWizard() {
    var i = S.wzStep;
    $("wbmWzSteps").innerHTML = WZ.map(function (st, j) {
      return '<li class="' + (j === i ? "on" : (j < i ? "done" : "")) + '"><button type="button" data-step="' + j + '"' + (j === i ? ' aria-current="step"' : "") +
        ' title="' + WBC.escAttr(st.n) + '"><i>' + (j + 1) + "</i><span>" + esc(st.short) + "</span></button></li>";
    }).join("");
    $("wbmWzTitle").textContent = "Google 登录配置向导 · " + (i + 1) + "/" + WZ.length + " " + WZ[i].n;
    $("wbmWzBody").innerHTML = wzStep(i);
    $("wbmWzBody").scrollTop = 0;
    $("wbmWzPrev").disabled = i === 0;
    $("wbmWzNext").textContent = i === WZ.length - 1 ? "完成" : "下一步";
    wzSay("");
    if (i === WZ.length - 1 && S.wzCheck) { renderCheck(S.wzCheck); }
    try { localStorage.setItem("wbm_wz_step", String(i)); } catch (e) {}
  }
  function openWizard(step, from, check) {
    loadAccounts().then(function () {
      var saved = 0;
      try { saved = +(localStorage.getItem("wbm_wz_step") || 0); } catch (e) {}
      S.wzStep = step >= 0 ? step : (S.google.configured ? 4 : Math.min(Math.max(saved || 0, 0), 4));
      if (check) { S.wzCheck = null; }
      renderWizard();
      openDlg("wbmWzMask", from);
      if (check) { runCheck(); }
    });
  }
  $("wbmWzSteps").addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("button[data-step]") : null;
    if (b) { S.wzStep = +b.getAttribute("data-step"); renderWizard(); }
  });
  $("wbmWzPrev").addEventListener("click", function () { if (S.wzStep > 0) { S.wzStep--; renderWizard(); } });
  $("wbmWzNext").addEventListener("click", function () {
    if (S.wzStep < WZ.length - 1) { S.wzStep++; renderWizard(); return; }
    closeDlg("wbmWzMask");
  });
  $("wbmWzBody").addEventListener("click", function (e) {
    var t = e.target, b = t.closest ? t.closest("button") : null;
    if (!b) { return; }
    if (b.hasAttribute("data-copy")) { copyFrom(b.parentNode.querySelector("input"), b); return; }
    if (b.id === "wbmWzCheck") { runCheck(); return; }
    if (b.id === "wbmWzAdd") { closeDlg("wbmWzMask"); setTimeout(function () { setTab("accounts"); editAccount(null, $("wbmAdd")); }, 150); return; }
    if (b.id === "wbmWzPubSave") {
      b.disabled = true;
      api("POST", "/api/mail/settings", { public_app_name: $("wbmWzName").value.trim(), public_contact: $("wbmWzMail").value.trim() }).then(function (r) {
        b.disabled = false;
        if (!r || !r.ok) { wzSay((r && r.msg) || "没保存成", true); return; }
        S.google = r.google || S.google; renderWizard(); wzSay("已保存，公开页已更新");
      });
      return;
    }
    if (b.id === "wbmWzSave") {
      var body = {}, gid = $("wbmWzId").value.trim(), gsec = $("wbmWzSec").value.trim();
      if (!gid) { wzSay("先填客户端 ID", true); return; }
      if (!gsec && !(S.google || {}).has_secret) { wzSay("先填客户端密钥", true); return; }
      body.google_client_id = gid;
      if (gsec) { body.google_client_secret = gsec; }
      b.disabled = true; wzSay("正在保存…");
      api("POST", "/api/mail/settings", body).then(function (r) {
        b.disabled = false;
        if (!r || !r.ok) { wzSay((r && r.msg) || "没保存成", true); return; }
        $("wbmWzSec").value = "";
        S.google = r.google || S.google;
        $("wbmWzSec").placeholder = S.google.has_secret ? "已设置，留空 = 不改" : "GOCSPX-…";
        wzSay("已保存，正在检查…");
        runCheck().then(function () { wzSay(""); });
      });
    }
  });

  /* ---------- 轮询：同步中每 3 秒看状态，平时页面可见时每 60 秒刷新列表 ---------- */
  function anyRunning() { return S.accounts.some(function (a) { return a.status && a.status.running; }); }
  function schedulePoll(soon) {
    clearTimeout(S.pollT);
    if (document.hidden) { return; }
    var wait = soon || anyRunning() ? 3000 : 60000;
    S.pollT = setTimeout(function () {
      var was = anyRunning() || soon;
      api("GET", "/api/mail/status").then(function (r) {
        if (!r || !r.ok) { schedulePoll(); return; }
        S.accounts = r.accounts || S.accounts;
        renderAlerts(); renderChips();
        if (S.tab === "accounts") { renderAccounts(); }
        if (was && !r.running) { load(false, true); return; }
        if (!r.running && !was) { load(false, true); return; }
        schedulePoll();
      });
    }, wait);
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { load(false, true); loadDrafts(); } });

  /* ---------- 实时更新（2026-12-02，WBC.onData）：新邮件到了、别的设备标了已读、Agent 起草了草稿…… ---------- */
  // 收件箱：按现在已加载的条数、现在的筛选（服务商 / 账号 / 未读 / 搜索）安静重读，保住滚动位置，不闪「正在加载」
  function reloadQuiet() {
    var y = window.pageYOffset || 0;
    S.liveN = Math.min(100, Math.max(S.limit, S.items.length));
    var p = load(false, true);
    S.liveN = 0;
    if (p && p.then) { p.then(function () { if ((window.pageYOffset || 0) !== y) { window.scrollTo(0, y); } }); }
  }
  // 草稿编辑框开着、这封草稿被别处改了（rev 变了）或删了：绝不覆盖正在写的，只出提示条，用户点了才换
  function checkDraft(changes) {
    var d = S.draft;
    if (!d || !d.id || !$("wbmDfMask").classList.contains("open")) { return; }
    var hit = false;
    changes.forEach(function (c) { if (c.type === "all" || !c.id || c.id === d.id) { hit = true; } });
    if (!hit) { return; }
    var who = WBC.byText(changes), by = who ? "被" + who : "在别的页面或设备上", host = $("wbmDfForm");
    WBC.api("GET", "/api/mail/draft?id=" + d.id).then(function (r) {
      if (S.draft !== d) { return; }
      var now = r.draft;
      if (!now || now.rev === d.rev) { return; }
      WBC.staleBar(host, { text: "这封草稿刚" + by + "改过" + (now.status === "sent" ? "，已经发出去了" : "") + "。" + (S.dirty ? "你这边还有没保存的改动，载入最新会放弃它们。" : ""),
        action: "载入最新", onAction: function () { if (S.draft === d) { showEditor(now); dsay("已载入最新"); } } });
    }, function (e) {
      if (S.draft === d && e.status === 404) { WBC.staleBar(host, { text: "这封草稿刚" + by + "删掉了。你这边写的还在框里，要留着就复制出去。", action: "知道了" }); }
    });
  }
  WBC.onData(["mail"], function () { reloadQuiet(); });
  WBC.onData(["mail_draft"], function (changes) { loadDrafts(); checkDraft(changes); });

  (function () {   // 当前页跳转方式登录 Google 回来：?oauth=ok|err&oauth_msg=…
    var m = /[?&]oauth=(ok|err)(?:&|$)/.exec(location.search), t = /[?&]oauth_msg=([^&]*)/.exec(location.search), msg = "";
    if (!m) { return; }
    try { msg = t ? decodeURIComponent(t[1].replace(/\+/g, " ")).slice(0, 200) : ""; } catch (e) { msg = ""; }
    setTimeout(function () { toast(msg || (m[1] === "ok" ? "Google 登录成功" : "Google 登录没成功"), m[1] !== "ok"); }, 300);
    syncUrl();
  })();
  loadAccounts().then(function () {
    renderAccounts();
    load(false).then(function () {
      if (S.focus) { openMail(S.focus, null); }
      if (S.dfocus) { openDraft(S.dfocus, null); }
    });
    loadDrafts();
  });
})();
