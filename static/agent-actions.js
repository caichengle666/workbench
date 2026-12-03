/* 工作台 · 首页「Agent 最近做了什么」（2026-12-02，wbcore/journal.py）
 * 首页卡片（内核卡 agent_actions）：点哪一条、点「全部」都打开 3D 弹窗（WBPop），不另开页面；地址带 ?aa=<记录 id> / ?aa=all 也会打开。
 * 弹窗：完整列表（GET /api/agent-actions，新的在前，「加载更多」翻页），能撤销的每条一个「撤销」按钮 →
 * 行内二次确认 → POST /api/agent-actions/undo {id} → toast 提示结果，这一条和已加载的首页小卡就地刷新，
 * 再在 window 上发 wb-data-change {source:"undo", type, id}，日历、待办等自己有状态的模块收到后各自重读。
 * 删除 / 清空（2026-12-02 用户反馈：记录删不掉、清不空）：每条右边一个 ×（POST /api/agent-actions/delete {id}），
 * 还能撤销的先弹 3D 确认「删掉后这条就不能撤销了」，别的直接删；底部「清空」（POST /api/agent-actions/clear）一律先弹 3D 确认，
 * 说明里写几条还能撤销。只删记录，不动对象本身。撤销记录（undo_of）服务器默认折叠进原条目，这里不再单独一行。
 * ES5，用 WBC（static/wb-common.js）。
 */
(function () {
  var modal = document.getElementById("aaModal");
  if (!modal || !window.WBC) { return; }
  var list = document.getElementById("aaList"), more = document.getElementById("aaMore"),
    box = modal.firstElementChild, esc = WBC.esc, escAttr = WBC.escAttr || WBC.esc, items = [], next = "", busy = false, from = null, focusId = "",
    clearBtn = document.getElementById("aaClear"), total = 0, nUndo = 0;
  var TYPES = { note: "随手记", file: "快传文件", clip: "剪贴板", mindmap: "思维导图", mail_draft: "邮件草稿", todo: "待办", rule: "联动规则" };

  function find(id) { for (var i = 0; i < items.length; i++) { if (items[i].id === id) { return i; } } return -1; }

  function rowHtml(it) {
    var ref = it.ref || {}, meta = [];
    meta.push(esc(it.agent || it.caller));
    if (it.when) { meta.push(esc(it.when)); }
    if (TYPES[ref.type]) { meta.push(esc(TYPES[ref.type])); }
    if (it.status === "undone" && it.undone_when) { meta.push("撤销于 " + esc(it.undone_when)); }
    var open = (ref.url && it.status !== "undone" && !it.undo_of) ? ' · <a class="aa-open" href="' + escAttr(ref.url) + '">打开</a>' : "";
    var side;
    if (it.can_undo) {
      side = '<button type="button" class="aa-undo" data-undo="' + escAttr(it.id) + '" aria-label="' + escAttr("撤销：" + it.summary) + '">撤销</button>';
    } else {
      side = it.status_text ? '<span class="aa-st aa-st-' + escAttr(it.late_status || it.status) + '">' + esc(it.status_text) + '</span>' : "";
    }
    side += '<button type="button" class="aa-del" data-del="' + escAttr(it.id) + '" aria-label="' + escAttr("删除这条记录：" + it.summary) +
      '" title="删除这条记录">×</button>';
    var why = (!it.can_undo && it.reason && !it.undo_of && it.status !== "undone") ? '<small class="aa-why">' + esc(it.reason) + '</small>' : "";
    var fail = (it.status === "undo_failed" && it.fail_msg && it.can_undo) ? '<small class="aa-why">上次没成：' + esc(it.fail_msg) + '</small>' : "";
    return '<div class="aa-row' + (it.undo_of ? " aa-sub" : "") + (it.id === focusId ? " aa-hit" : "") + '" role="listitem" data-id="' + escAttr(it.id) + '">' +
      '<div class="aa-main"><div class="aa-sum">' + (it.undo_of ? "↩ " : "") + esc(it.summary) + '</div>' +
      '<small class="aa-meta">' + meta.join(" · ") + open + '</small>' + why + fail + '</div>' +
      '<div class="aa-side">' + side + '</div>' +
      '<div class="aa-confirm" hidden><span>确定撤销？' + esc(it.undo_of ? "" : "会把它还原成 Agent 动手之前的样子。") + '</span>' +
      '<button type="button" class="aa-no">取消</button><button type="button" class="aa-yes" data-yes="' + escAttr(it.id) + '">确认撤销</button></div>' +
      '</div>';
  }

  function render() {
    if (!items.length) {
      list.innerHTML = '<div class="aa-empty meta">这里暂时没有记录。Agent 帮你建的、改的东西都会记在这里，7 天内能一键撤销，30 天后自动清掉。</div>';
    } else {
      var h = "";
      for (var i = 0; i < items.length; i++) { h += rowHtml(items[i]); }
      list.innerHTML = h;
    }
    more.hidden = !next;
    if (clearBtn) { clearBtn.disabled = !items.length; }
    if (focusId) {
      var hit = list.querySelector(".aa-hit");
      if (hit && hit.scrollIntoView) { try { hit.scrollIntoView({ block: "nearest" }); } catch (e) {} }
    }
  }

  function load(append) {
    if (busy) { return; }
    busy = true;
    if (!append) { list.innerHTML = '<div class="meta">加载中…</div>'; more.hidden = true; }
    else { more.disabled = true; more.textContent = "加载中…"; }
    WBC.api("GET", "/api/agent-actions?limit=30" + (append && next ? "&before=" + encodeURIComponent(next) : ""), null, { soft: 1 }).then(function (d) {
      busy = false; more.disabled = false; more.textContent = "加载更多";
      if (!d || !d.ok) {
        if (!append) { list.innerHTML = '<div class="aa-empty meta">读不到操作记录：' + esc((d && d.msg) || "") + '</div>'; }
        else { WBC.toast((d && d.msg) || "没加载出来，再点一次", { err: 1 }); }
        return;
      }
      items = append ? items.concat(d.items || []) : (d.items || []);
      next = d.next || ""; total = d.total || 0; nUndo = d.undoable || 0;
      render();
    });
  }

  // 撤销成功后首页其他地方也要跟着变（2026-12-02 用户反馈：撤销了待办，日历当天待办还在）：
  // 1) 已加载的首页小卡（本卡 + 包的标准卡片）一次请求重取；2) 发 wb-data-change 事件，日历、待办等自己有状态的模块各自重读。
  function refreshCards() {
    var ids = [], boxes = {};
    Array.prototype.forEach.call(document.querySelectorAll(".hc-card[data-card]"), function (card) {
      var id = card.getAttribute("data-card"), b = card.querySelector(".widget-b");
      if (!id || !b || b.hasAttribute("data-lz") || boxes[id]) { return; }
      boxes[id] = b; ids.push(id);
    });
    if (!ids.length) { return; }
    WBC.api("GET", "/api/home/cards?ids=" + encodeURIComponent(ids.join(",")), null, { soft: 1 }).then(function (d) {
      var cards = (d && d.cards) || {}, hit = false;
      for (var id in boxes) {
        if (boxes.hasOwnProperty(id) && cards[id] && cards[id].ok) { boxes[id].innerHTML = cards[id].html || ""; hit = true; }
      }
      if (hit) { try { window.dispatchEvent(new Event("resize")); } catch (e) {} }
    });
  }

  function announce(it) {
    var ref = (it && it.ref) || {}, detail = { source: "undo", type: ref.type || "", id: ref.id || "" }, ev;
    try { ev = new CustomEvent("wb-data-change", { detail: detail }); }
    catch (e) { try { ev = document.createEvent("CustomEvent"); ev.initCustomEvent("wb-data-change", false, false, detail); } catch (e2) { return; } }
    try { window.dispatchEvent(ev); } catch (e3) {}
  }

  // 实时更新（2026-12-02）：弹窗开着时别处（Agent 又做了事、另一台设备撤销了）有变化，安静重读已加载的条数，保住滚动位置；
  // 有一条正在二次确认时先不动，取消确认后再读（首页卡片本身由 home-layout.js 按 data-live 重取）
  var stale = false;
  function quiet() {
    if (!modal.classList.contains("open")) { stale = false; return; }
    if (busy || list.querySelector(".aa-arm") || cfmOpen()) { stale = true; return; }
    stale = false; busy = true;
    var n = Math.min(100, Math.max(30, items.length)), y = list.scrollTop, y2 = box.scrollTop;
    WBC.api("GET", "/api/agent-actions?limit=" + n, null, { soft: 1 }).then(function (d) {
      busy = false;
      if (!d || !d.ok || list.querySelector(".aa-arm") || cfmOpen()) { stale = true; return; }
      items = d.items || []; next = d.next || ""; total = d.total || 0; nUndo = d.undoable || 0;
      var keep = focusId; focusId = "";
      render(); focusId = keep;
      list.scrollTop = y; box.scrollTop = y2;
    });
  }
  WBC.onData(["agent_action"], quiet);

  function setConfirm(row, on) {
    var c = row.querySelector(".aa-confirm"), s = row.querySelector(".aa-side");
    if (!c) { return; }
    c.hidden = !on; if (s) { s.hidden = on; }
    if (!on && stale) { setTimeout(quiet, 0); }
    row.classList.toggle("aa-arm", on);
    if (on) { var y = c.querySelector(".aa-yes"); if (y) { y.focus(); } }
    else { var u = row.querySelector(".aa-undo"); if (u) { u.focus(); } }
  }

  function doUndo(id, btn) {
    btn.disabled = true; btn.textContent = "撤销中…";
    WBC.post("/api/agent-actions/undo", { id: id }, { soft: 1 }).then(function (d) {
      var ok = d && d.ok;
      WBC.toast((d && d.msg) || (ok ? "已撤销" : "撤销没成"), { err: !ok, ms: ok ? 2600 : 4200 });
      var i = find(id);
      if (i >= 0 && d && d.item) { items[i] = d.item; }
      if (ok) { load(false); refreshCards(); announce(i >= 0 ? items[i] : d.item); } else { render(); }
    });
  }

  /* ---- 删除 / 清空的 3D 确认窗（压在本弹窗上面，role=alertdialog）---- */
  var cfm = null, cfmBox = null, cfmFrom = null, cfmGo = null;
  function cfmOpen() { return !!(cfm && cfm.classList.contains("open")); }
  function buildCfm() {
    if (cfm) { return; }
    cfm = document.createElement("div");
    cfm.className = "cd-modal aa-cfm";
    cfm.id = "aaCfm";
    cfm.setAttribute("role", "alertdialog");
    cfm.setAttribute("aria-modal", "true");
    cfm.setAttribute("aria-labelledby", "aaCfmT");
    cfm.setAttribute("aria-describedby", "aaCfmD");
    cfm.innerHTML = '<div class="cd-modal-box wb-solid wb-glass aa-cbox"><h3 id="aaCfmT"></h3><div class="aa-cdesc" id="aaCfmD"></div>' +
      '<div class="aa-cacts"><button type="button" class="aa-cno" id="aaCfmNo">取消</button>' +
      '<button type="button" class="aa-cyes" id="aaCfmOk"></button></div></div>';
    document.body.appendChild(cfm);
    cfmBox = cfm.firstElementChild;
    cfm.addEventListener("click", function (e) { if (e.target === cfm) { closeCfm(); } });
    document.getElementById("aaCfmNo").addEventListener("click", function () { closeCfm(); });
    document.getElementById("aaCfmOk").addEventListener("click", function () {
      var go = cfmGo; cfmGo = null;
      closeCfm(true);
      if (go) { go(); }
    });
  }
  function askCfm(src, title, desc, okText, go) {
    buildCfm();
    cfmFrom = src || null; cfmGo = go;
    document.getElementById("aaCfmT").textContent = title;
    document.getElementById("aaCfmD").textContent = desc;
    document.getElementById("aaCfmOk").textContent = okText;
    if (window.WBPop) { WBPop.open(cfm, cfmBox, cfmFrom); } else { cfm.classList.add("open"); }
    try { document.getElementById("aaCfmNo").focus(); } catch (e) {}
  }
  function closeCfm(keepFocus) {
    if (!cfmOpen()) { return; }
    cfmGo = null;
    if (window.WBPop) { WBPop.close(cfm, cfmBox, cfmFrom); } else { cfm.classList.remove("open"); }
    if (!keepFocus) { try { if (cfmFrom && cfmFrom.focus && cfmFrom.isConnected !== false) { cfmFrom.focus(); } } catch (e) {} }
    if (stale) { setTimeout(quiet, 300); }
  }

  function afterGone() {
    refreshCards();
    try { if (box && box.focus && document.activeElement === document.body) { document.getElementById("aaDone").focus(); } } catch (e) {}
  }

  function doDelete(id, btn) {
    if (btn) { btn.disabled = true; }
    WBC.post("/api/agent-actions/delete", { id: id }, { soft: 1 }).then(function (d) {
      var ok = d && d.ok;
      WBC.toast((d && d.msg) || (ok ? "已删除" : "没删成"), { err: !ok, ms: ok ? 2200 : 4200 });
      if (ok) {
        var i = find(id);
        if (i >= 0) { items.splice(i, 1); total = Math.max(0, total - 1); }
        render(); afterGone();
        if (!items.length && next) { load(false); }
      } else {
        if (btn) { btn.disabled = false; }
        load(false);   // 没删成（已经被别处删了 / 正在撤销）：按服务器上的重读
      }
    });
  }

  function askDelete(id, btn) {
    var i = find(id), it = i >= 0 ? items[i] : null;
    if (!it || !it.can_undo) { doDelete(id, btn); return; }
    askCfm(btn, "删除这条记录？", "「" + it.summary + "」删掉后这条就不能撤销了。只删记录，Agent 建的、改的东西本身不动。", "删除",
      function () { doDelete(id, list.querySelector('.aa-del[data-del="' + id + '"]')); });
  }

  function doClear() {
    if (clearBtn) { clearBtn.disabled = true; }
    WBC.post("/api/agent-actions/clear", {}, { soft: 1 }).then(function (d) {
      var ok = d && d.ok;
      WBC.toast((d && d.msg) || (ok ? "已清空" : "没清成"), { err: !ok, ms: ok ? 2200 : 4200 });
      if (ok) { items = []; next = ""; total = 0; nUndo = 0; focusId = ""; render(); afterGone(); }
      else if (clearBtn) { clearBtn.disabled = !items.length; }
    });
  }

  function askClear() {
    if (!clearBtn || clearBtn.disabled) { return; }
    clearBtn.disabled = true;
    // 先取一次最新的条数（别的设备可能刚加 / 删过），说明里写准
    WBC.api("GET", "/api/agent-actions?limit=1", null, { soft: 1 }).then(function (d) {
      clearBtn.disabled = !items.length;
      if (d && d.ok) { total = d.total || 0; nUndo = d.undoable || 0; }
      if (!total) { items = []; next = ""; render(); afterGone(); WBC.toast("已经是空的了", { ms: 2000 }); return; }
      var desc = nUndo ? ("其中 " + nUndo + " 条还能撤销，清掉后就撤销不了了。") : "这些记录都已经不能撤销了。";
      askCfm(clearBtn, "清空全部 " + total + " 条记录？", desc + "只删记录，Agent 建的、改的东西本身不动。", "清空", doClear);
    });
  }
  if (clearBtn) { clearBtn.addEventListener("click", askClear); }

  list.addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("button") : null;
    if (!b) { return; }
    var row = b.closest(".aa-row");
    if (!row) { return; }
    if (b.classList.contains("aa-del")) { askDelete(b.getAttribute("data-del"), b); }
    else if (b.classList.contains("aa-undo")) { setConfirm(row, true); }
    else if (b.classList.contains("aa-no")) { setConfirm(row, false); }
    else if (b.classList.contains("aa-yes")) { doUndo(b.getAttribute("data-yes"), b); }
  });
  more.addEventListener("click", function () { load(true); });

  function open(src, id) {
    from = src || null; focusId = id || "";
    if (!modal.classList.contains("open")) {
      if (window.WBPop) { WBPop.open(modal, box, from); } else { modal.classList.add("open"); }
    }
    load(false);
  }
  function close() {
    if (!modal.classList.contains("open")) { return; }
    closeCfm(true);
    if (window.WBPop) { WBPop.close(modal, box, from); } else { modal.classList.remove("open"); }
    try { if (from && from.focus) { from.focus(); } } catch (e) {}
  }
  modal.addEventListener("click", function (e) { if (e.target === modal) { close(); } });
  document.getElementById("aaClose").addEventListener("click", close);
  document.getElementById("aaDone").addEventListener("click", close);
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" && e.key !== "Esc") { return; }
    if (cfmOpen()) { closeCfm(); return; }       // 先关确认窗，再按一次才关列表
    if (modal.classList.contains("open")) { close(); }
  });

  function aaOf(href) {
    var m = /[?&]aa=([A-Za-z0-9-]{1,20})/.exec(href || "");
    return m ? m[1] : "";
  }
  /* 卡片：点标题旁「全部」、点哪一条都在这里开弹窗（链接本身是 /?aa=…，脚本没加载时照样能打开首页再开弹窗）。
   * 捕获阶段：抢在外壳的切页拦截前 preventDefault（同插件弹窗）；Ctrl / 中键照常跳页 */
  document.addEventListener("click", function (e) {
    var a = e.target.closest ? e.target.closest("a[href]") : null;
    if (!a || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || !a.closest('[data-card="agent_actions"]')) { return; }
    var id = aaOf(a.getAttribute("href"));
    if (!id) { return; }
    e.preventDefault();
    open(a, id === "all" ? "" : id);
  }, true);
  var first = aaOf(location.search);
  if (first) {
    open(document.querySelector('[data-card="agent_actions"]'), first === "all" ? "" : first);
    try { history.replaceState(null, "", location.pathname + location.search.replace(/([?&])aa=[^&]*&?/, "$1").replace(/[?&]$/, "") + location.hash); } catch (e) {}
  }
})();
