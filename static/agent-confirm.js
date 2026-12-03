/* 工作台 · Agent 待确认弹窗 + 系统设置「让 Agent 直接动手（能撤销的）」（2026-12-02 二期，后端 wbcore/agent_confirm.py）
 *
 * 弹窗：每个工作台页面都加载本文件。有等你确认的（Agent 想做撤销不了的事、对外发送 / 删除 / 恢复备份 / 花钱、高风险，
 *   或总开关关着时 Agent 的每次写操作），弹 3D 窗（WBPop）「<Agent> 想要 X」，按钮 [拒绝] [允许这一次]，
 *   旧的在前一条一条处理；倒计时到 0（10 分钟）服务器视为拒绝。
 *   GET /api/agent-confirm 取队列；POST /api/agent-confirm/decide {id, op: approve|deny}。
 *   实时广播（WBC.onData，数据域 agent_confirm）：别的页面 / 设备 / 会话卡片处理了，这里的弹窗跟着关；新来的马上弹。
 *   「稍后」（× / Esc）只是先收起：右下角留一个「N 条等你确认」小标，点它再打开；刷新页面或有新的一条时重新弹。
 * 设置页：#acSet 卡片里画总开关（role=switch，样式同「编辑首页」的开关），POST /api/agent-confirm/switch {on}。
 * ES5，用 WBC（static/wb-common.js）。
 */
(function () {
  if (!window.WBC || window.__wbAgentConfirm) { return; }
  window.__wbAgentConfirm = 1;
  var esc = WBC.esc, items = [], cur = null, base = 0, direct = null, loading = false, again = false, busy = false,
    snoozed = {}, mine = {}, modal = null, box = null, pill = null, timer = null, from = null, swBusy = false;

  /* ---------------- 弹窗 ---------------- */
  function build() {
    if (modal) { return; }
    modal = document.createElement("div");
    modal.className = "cd-modal ac-modal";
    modal.id = "acModal";
    modal.setAttribute("role", "alertdialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "acTitle");
    modal.setAttribute("aria-describedby", "acWhy");
    modal.innerHTML = '<div class="cd-modal-box wb-solid wb-glass ac-box">' +
      '<div class="ac-top"><span class="ac-kicker">需要你确认</span>' +
      '<button type="button" class="ac-x" id="acLater" aria-label="稍后再说（先收起）" title="稍后再说">×</button></div>' +
      '<h3 id="acTitle"></h3>' +
      '<div class="ac-why" id="acWhy"></div>' +
      '<pre class="ac-params" id="acParams" hidden></pre>' +
      '<div class="ac-meta" id="acMeta" aria-live="polite"></div>' +
      '<div class="ac-btns"><button type="button" class="ac-deny" id="acDeny">拒绝</button>' +
      '<button type="button" class="ac-ok" id="acOk">允许这一次</button></div></div>';
    document.body.appendChild(modal);
    box = modal.firstElementChild;
    document.getElementById("acDeny").addEventListener("click", function () { decide("deny"); });
    document.getElementById("acOk").addEventListener("click", function () { decide("approve"); });
    document.getElementById("acLater").addEventListener("click", later);
    document.addEventListener("keydown", function (e) {
      if ((e.key === "Escape" || e.key === "Esc") && isOpen()) { e.preventDefault(); later(); }
    });
  }

  function isOpen() { return !!modal && modal.classList.contains("open"); }

  function left(it) { return Math.max(0, Math.round(it.left - (Date.now() - base) / 1000)); }

  function mmss(s) { var m = Math.floor(s / 60), r = s % 60; return m + ":" + (r < 10 ? "0" : "") + r; }

  function fill() {
    if (!cur) { return; }
    document.getElementById("acTitle").innerHTML = esc(cur.agent || "Agent") + ' 想要<span class="ac-what">' + esc(cur.title) + "</span>";
    document.getElementById("acWhy").textContent = (cur.why ? cur.why + "。" : "") + "你点「允许这一次」才会执行，执行结果会告诉它。";
    var p = document.getElementById("acParams");
    p.hidden = !cur.params_text;
    p.textContent = cur.params_text || "";
    meta();
    var ok = document.getElementById("acOk"), no = document.getElementById("acDeny");
    ok.disabled = no.disabled = busy;
    ok.textContent = busy ? "执行中…" : "允许这一次";
  }

  function meta() {
    var el = document.getElementById("acMeta");
    if (!el || !cur) { return; }
    var n = items.length - 1;
    el.textContent = "还剩 " + mmss(left(cur)) + "，到时没处理视为拒绝" + (n > 0 ? " · 后面还有 " + n + " 条" : "");
  }

  function open() {
    build();
    fill();
    if (!isOpen()) {
      from = document.activeElement;
      if (window.WBPop) { WBPop.open(modal, box, pill && !pill.hidden ? pill : null); } else { modal.classList.add("open"); }
      try { document.getElementById("acOk").focus(); } catch (e) {}
    }
    startTick();
  }

  function close() {
    stopTick();
    if (!isOpen()) { return; }
    if (window.WBPop) { WBPop.close(modal, box, null); } else { modal.classList.remove("open"); }
    try { if (from && from.focus && document.contains(from)) { from.focus(); } } catch (e) {}
  }

  function later() {
    if (cur) { snoozed[cur.id] = 1; }
    close();
    showPill();
  }

  function showPill() {
    var n = items.length;
    // 弹窗正在播关闭动画时 WBPop 还留着 .open（动画完才去掉）：这时也算关了，不然「稍后」之后小标出不来
    if (!n || (isOpen() && !(box && box._wbClosing))) { if (pill) { pill.hidden = true; } return; }
    if (!pill) {
      pill = document.createElement("button");
      pill.type = "button";
      pill.className = "ac-pill";
      pill.id = "acPill";
      pill.addEventListener("click", function () { snoozed = {}; cur = items[0] || null; if (cur) { open(); } pill.hidden = true; });
      document.body.appendChild(pill);
    }
    pill.textContent = n + " 条等你确认";
    pill.setAttribute("aria-label", "Agent 有 " + n + " 条操作等你确认，点开处理");
    pill.hidden = false;
  }

  function startTick() {
    if (timer) { return; }
    timer = setInterval(function () {
      if (!cur) { stopTick(); return; }
      meta();
      if (left(cur) <= 0) { stopTick(); load(); }   // 到点：服务器那边已视为拒绝，重读
    }, 1000);
  }

  function stopTick() { if (timer) { clearInterval(timer); timer = null; } }

  function find(id) { for (var i = 0; i < items.length; i++) { if (items[i].id === id) { return items[i]; } } return null; }

  function sync() {
    if (busy) { return; }
    var was = cur;
    if (was && !find(was.id)) {   // 这一条不在队列里了：别的页面 / 设备 / 会话卡片处理了，或超时了
      cur = null;
      if (!mine[was.id] && isOpen()) { WBC.toast("「" + was.title + "」已在别处处理或已超时", { ms: 3200 }); }
    }
    var next = null;
    for (var i = 0; i < items.length; i++) { if (!snoozed[items[i].id]) { next = items[i]; break; } }
    if (cur && find(cur.id)) { cur = find(cur.id); next = cur; }
    if (!next) {
      cur = null;
      close();
      showPill();
      return;
    }
    cur = next;
    if (pill) { pill.hidden = true; }
    open();
  }

  /* 慢执行提示去重：{id: 已提示的状态}，存 localStorage，所有工作台页面和标签页共用；最多留 50 条。
     localStorage 用不了（隐私模式等）时退回本页内存，最多本页内不重复。 */
  var LATE_KEY = "wb_ac_late_seen", LATE_TOAST_SEC = 300, lateMem = {};
  function lateSeenAll() {
    try { var o = JSON.parse(localStorage.getItem(LATE_KEY) || "{}"); if (o && typeof o === "object") { lateMem = o; } } catch (e) {}
    return lateMem;
  }
  function lateSeenGet(id) { return lateSeenAll()[id] || ""; }
  function lateSeenPut(id, st) {
    var m = lateSeenAll(), keys = [], i;
    delete m[id]; m[id] = st;
    for (i in m) { if (m.hasOwnProperty(i)) { keys.push(i); } }
    for (i = 0; i < keys.length - 50; i++) { delete m[keys[i]]; }
    lateMem = m;
    try { localStorage.setItem(LATE_KEY, JSON.stringify(m)); } catch (e) {}
  }

  function decide(op) {
    if (!cur || busy) { return; }
    var it = cur;
    busy = true; mine[it.id] = 1; fill();
    WBC.post("/api/agent-confirm/decide", { id: it.id, op: op }, { soft: 1, net: "网络断了，没处理成，再点一次" }).then(function (d) {
      busy = false;
      d = d || {};
      var handled = d.ok || typeof d.status === "string";   // 成功 / 执行失败 / 已被别处处理（409 带 status）都算这条结束了
      if (d.status === "running_late") {
        lateSeenPut(it.id, "running_late");
        WBC.toast(d.msg || "执行较慢，仍在后台执行；先查确认结果，不要直接重试", { ms: 6000 });
      } else if (d.status === "done_late") {
        lateSeenPut(it.id, "done_late");
        WBC.toast(d.msg || "执行较慢，已在后台完成", { ms: 4200 });
      } else if (d.ok) {
        WBC.toast(op === "deny" ? "已拒绝，告诉 Agent 了" : "已允许，执行完了，结果告诉 Agent 了", { ms: 2600 });
      } else {
        WBC.toast(d.msg || "没处理成，再点一次", { err: 1, ms: 4600 });
      }
      if (handled) {
        items = items.filter(function (x) { return x.id !== it.id; });
        cur = null;
      } else {
        delete mine[it.id];
      }
      fill(); sync(); load();
    });
  }

  /* ---------------- 设置页总开关 ---------------- */
  function renderSet() {
    var card = document.getElementById("acSet");
    if (!card || direct === null || swBusy) { return; }
    var b = card.querySelector(".widget-b");
    if (!b) { return; }
    b.innerHTML = '<div class="ac-row">' +
      '<div class="ac-lab"><b id="acSwLab">让 Agent 直接动手（能撤销的）</b>' +
      '<small id="acSwSub">' + (direct ? "开着：能撤销的事 Agent 直接做，做完记在首页「Agent 最近做了什么」，7 天内能一键撤销"
        : "关着：Agent 每次要改数据都会弹窗问你，你点「允许这一次」才做") + '</small>' +
      '<small>用户插件和 Agent 试跑的草稿代码在服务器上直接运行，不受这个开关约束。只启用你信任的插件。</small></div>' +
      '<button type="button" class="ac-sw" role="switch" id="acSw" aria-checked="' + (direct ? "true" : "false") + '" aria-labelledby="acSwLab" aria-describedby="acSwSub"><i></i></button></div>' +
      '<div class="ak-meta">撤销不了的、对外发送、删除、恢复备份、花钱的操作，不管开关开没开，每次都会弹窗问你；10 分钟没人处理视为拒绝。' +
      '读取类开关（比如邮箱「允许 Agent 读邮件」）在各插件自己的设置里，不受这里影响。' +
      (items.length ? ' 现在有 <b>' + items.length + '</b> 条等你确认。' : '') + '</div>' +
      '<div class="ak-res" id="acSwRes" role="status"></div>';
    document.getElementById("acSw").addEventListener("click", toggle);
  }

  function toggle() {
    if (swBusy || direct === null) { return; }
    var on = !direct, sw = document.getElementById("acSw");
    swBusy = true;
    if (sw) { sw.setAttribute("aria-checked", on ? "true" : "false"); sw.disabled = true; }
    WBC.post("/api/agent-confirm/switch", { on: on }, { soft: 1 }).then(function (d) {
      swBusy = false;
      if (d && d.ok) {
        direct = !!d.direct;
        renderSet();
        WBC.toast(direct ? "已打开：能撤销的事 Agent 直接做" : "已关闭：Agent 每次改数据都会先问你", { ms: 2600 });
      } else {
        renderSet();
        var r = document.getElementById("acSwRes");
        if (r) { r.className = "ak-res bad"; r.textContent = "✗ " + ((d && d.msg) || "没保存上"); }
      }
    });
  }

  /* ---------------- 读队列 ---------------- */
  function load() {
    if (loading) { again = true; return; }
    loading = true;
    WBC.api("GET", "/api/agent-confirm", null, { soft: 1 }).then(function (d) {
      loading = false;
      if (d && d.ok) {
        var late = d.late || [];
        for (var li = 0; li < late.length; li++) {
          var l = late[li];
          /* 同一条同一状态只提示一次（跨页面，记在 localStorage）；只提示最近 LATE_TOAST_SEC 秒内变化的。
             decide() 里当场提示过的也会记进来，所以切页后不会再弹。 */
          if (lateSeenGet(l.id) === l.status) { continue; }
          lateSeenPut(l.id, l.status);
          if (typeof l.late_age === "number" && l.late_age > LATE_TOAST_SEC) { continue; }
          if (l.status === "running_late") {
            WBC.toast("执行较慢，仍在后台执行；先查确认结果，不要直接重试", { ms: 6000 });
          } else if (l.status === "done_late") {
            WBC.toast("执行较慢，已在后台完成", { ms: 4200 });
          }
        }
        items = d.items || [];
        base = Date.now();
        direct = !!d.direct;
        for (var k in snoozed) { if (snoozed.hasOwnProperty(k) && !find(k)) { delete snoozed[k]; } }
        renderSet();
        sync();
      } else if (document.getElementById("acSet") && direct === null) {
        var b = document.querySelector("#acSet .widget-b");
        if (b) { b.innerHTML = '<div class="meta">读不到设置：' + esc((d && d.msg) || "") + '</div>'; }
      }
      if (again) { again = false; load(); }
    });
  }

  WBC.onData(["agent_confirm"], function () { load(); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { load(); } });
  setInterval(function () { if (!document.hidden) { load(); } }, 60000);   // 兜底：实时连接断了也最多一分钟看到
  if (document.readyState === "loading") { document.addEventListener("DOMContentLoaded", load); } else { load(); }
  window.WBAgentConfirm = { reload: load };
})();
