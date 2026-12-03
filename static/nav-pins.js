/* 插件页导航开关（手机底栏 / PC 侧栏）。ES5。
   2026-11-28 改版：开关放在「全部插件」里每个插件自己的卡片上（卡片里的 .np-slot[data-nav-for="pack:<id>"|"plugin:<id>"]），
   首页、Agent 这类内核入口在页面顶部一行「内核入口」（#navPins），「恢复默认」是那一行里的小按钮。
   2026-11-28 再加：提示文字旁「手机底栏固定位」数字（− / 输入框 / +，1–6，默认 4），改了 POST {mobile_slots} 保存。
   接口 GET/POST /api/nav/pins（wbcore/navpins.py）；切换后重新取本页 HTML，只替换侧栏和底栏，不整页刷新。 */
(function () {
  var box = document.getElementById("navPins");
  var state = null, busy = {};
  var esc = WBC.esc;   // 公共库 static/wb-common.js
  function api(method, body) { return WBC.api(method, "/api/nav/pins", body, { cache: "no-store", strict: true, fail: "保存失败" }); }
  function toast(t) { WBC.toast(t, { id: "npToast", cls: "np-toast", ms: 1800 }); }
  function sw(e, dev) {
    var on = !!e[dev] && e.enabled, locked = dev === "pc" ? e.locked_pc : e.locked_mobile, dis = !e.enabled || locked || busy[e.id + "/" + dev];
    var name = dev === "pc" ? "PC 侧栏" : "手机底栏";
    var tip = !e.enabled ? "插件已停用，启用后才能放进导航" : (locked ? "内核入口，始终显示" : "");
    return '<label class="np-cell' + (dis ? " dis" : "") + '"' + (tip ? ' title="' + esc(tip) + '"' : "") + '><span class="np-cl">' + name + '</span>' +
      '<button type="button" class="np-sw" role="switch" data-id="' + esc(e.id) + '" data-dev="' + dev + '" aria-checked="' + (on ? "true" : "false") + '"' +
      ' aria-label="' + esc(e.title) + " " + name + '"' + (dis ? " disabled" : "") + "></button></label>";
  }
  function pair(e, withName) {
    return '<div class="np-pair" data-row="' + esc(e.id) + '">' + (withName ? '<span class="np-pn">' + esc(e.title) + "</span>" : '<span class="np-pn">导航</span>') +
      sw(e, "mobile") + sw(e, "pc") + "</div>";
  }
  function titleOf(id) { for (var i = 0; i < state.entries.length; i++) if (state.entries[i].id === id) return state.entries[i].short || state.entries[i].title; return id; }
  // 卡片里的开关：pack:<包 id> 对应这个包登记的全部导航入口；plugin:<插件 id> 对应 plugin:<id>
  function entriesFor(key) {
    if (!state) return [];
    var i = key.indexOf(":"), kind = key.slice(0, i), id = key.slice(i + 1);
    return state.entries.filter(function (e) { return kind === "pack" ? (e.kind === "pack" && e.pack === id) : (e.kind === "plugin" && e.id === "plugin:" + id); });
  }
  function fill() {
    if (!state) return;
    var slots = document.querySelectorAll(".np-slot[data-nav-for]");
    for (var i = 0; i < slots.length; i++) {
      var es = entriesFor(slots[i].getAttribute("data-nav-for"));
      var h = es.map(function (e) { return pair(e, es.length > 1); }).join("");
      if (slots[i].innerHTML !== h) slots[i].innerHTML = h;
      slots[i].style.display = h ? "" : "none";
    }
  }
  function renderCore() {
    if (!box || !state) return;
    var core = state.entries.filter(function (e) { return e.kind === "core"; });
    var nPin = state.entries.filter(function (e) { return e.enabled && e.mobile && e.id !== "home"; }).length;
    var n = state.mobile_slots || state.bar_max, lo = state.mobile_slots_min || 1, hi = state.mobile_slots_max || 6;
    box.innerHTML = '<div class="np-core-h"><b>内核入口</b><span class="np-hint">插件的导航开关在下面各自的卡片上</span>' +
      '<span class="np-slots"><label for="npSlots">手机底栏固定位</label>' +
      '<button type="button" class="np-step" data-step="-1" aria-label="减少一个"' + (n <= lo || busy.slots ? " disabled" : "") + '>−</button>' +
      '<input id="npSlots" type="number" inputmode="numeric" min="' + lo + '" max="' + hi + '" step="1" value="' + n + '"' + (busy.slots ? " disabled" : "") + '>' +
      '<button type="button" class="np-step" data-step="1" aria-label="增加一个"' + (n >= hi || busy.slots ? " disabled" : "") + '>+</button></span>' +
      '<button type="button" class="np-reset" id="npReset" title="手机底栏、PC 侧栏和固定位数都恢复成默认">恢复默认</button></div>' +
      '<div class="np-core">' + core.map(function (e) { return pair(e, true); }).join("") + "</div>" +
      '<div class="np-foot">手机底栏：' + esc(state.bar.map(titleOf).join("、")) + "、更多（首页 + " + n + " 个固定位" +
      (nPin > state.bar_max ? "，多固定的 " + (nPin - state.bar_max) + " 个在「更多」里" : "") + "）。设置存服务器，所有设备同步。</div>";
  }
  function render() { renderCore(); fill(); }
  // 和插件页「启用/停用」后的做法一样：重新取本页 HTML，只换侧栏（保留底部按钮区）和底栏
  function refreshNav() {
    return fetch(location.href, { credentials: "same-origin", cache: "no-store" }).then(function (r) { return r.text(); }).then(function (t) {
      var T = document, d = new DOMParser().parseFromString(t, "text/html");
      var nv = T.querySelector("aside.nav"), nn = d.querySelector("aside.nav");
      if (nv && nn) {
        var ft = nv.querySelector(".nav-foot");
        Array.prototype.slice.call(nv.children).forEach(function (c) { if (c !== ft) c.parentNode.removeChild(c); });
        Array.prototype.forEach.call(nn.children, function (c) { if (!c.classList.contains("nav-foot")) nv.insertBefore(T.importNode(c, true), ft); });
      }
      var bb = T.querySelector("nav.bottombar"), bn = d.querySelector("nav.bottombar");
      if (bb && bn) {
        bb.className = bn.className; bb.setAttribute("data-n", bn.getAttribute("data-n") || "");
        var mt = T.getElementById("moreTab"), mn = d.getElementById("moreTab");
        Array.prototype.slice.call(bb.children).forEach(function (c) { if (c !== mt) c.parentNode.removeChild(c); });
        Array.prototype.forEach.call(bn.children, function (c) { if (c.id !== "moreTab") bb.insertBefore(T.importNode(c, true), mt); });
        if (mt && mn) mt.className = mn.className;
      }
    }).catch(function () {});
  }
  function load() {
    api("GET").then(function (j) { state = j; render(); }).catch(function (e) { if (box) box.innerHTML = '<div class="meta">导航设置读取失败：' + esc(e.message) + "</div>"; });
  }
  function setSlots(v) {
    var lo = state.mobile_slots_min || 1, hi = state.mobile_slots_max || 6;
    v = parseInt(v, 10);
    if (isNaN(v)) { render(); toast("请输入 " + lo + "–" + hi + " 的整数"); return; }
    v = Math.max(lo, Math.min(hi, v));
    if (v === state.mobile_slots) { render(); return; }
    busy.slots = true; render();
    api("POST", { mobile_slots: v }).then(function (j) {
      delete busy.slots; state = j; render(); refreshNav(); toast("手机底栏固定位：" + j.mobile_slots + " 个");
    }).catch(function (err) { delete busy.slots; render(); toast(err.message); });
  }
  document.addEventListener("change", function (e) { if (e.target && e.target.id === "npSlots") setSlots(e.target.value); });
  document.addEventListener("keydown", function (e) { if (e.target && e.target.id === "npSlots" && e.keyCode === 13) { e.preventDefault(); e.target.blur(); } });
  document.addEventListener("click", function (e) {
    var st = e.target.closest ? e.target.closest(".np-step") : null;
    if (st) { e.preventDefault(); if (!st.disabled && state) setSlots(state.mobile_slots + parseInt(st.getAttribute("data-step"), 10)); return; }
    var b = e.target.closest ? e.target.closest(".np-sw,#npReset") : null;
    if (!b) return;
    e.preventDefault();   // 开关包在 <label> 里，防止重复触发
    if (b.disabled) return;
    if (b.id === "npReset") {
      if (!confirm("把手机底栏、PC 侧栏和固定位数（4 个）都恢复成默认？")) return;
      api("POST", { reset: true }).then(function (j) { state = j; render(); refreshNav(); toast("已恢复默认导航"); }).catch(function (err) { toast(err.message); });
      return;
    }
    var id = b.getAttribute("data-id"), dev = b.getAttribute("data-dev"), on = b.getAttribute("aria-checked") !== "true", k = id + "/" + dev;
    busy[k] = true; b.setAttribute("aria-checked", on ? "true" : "false"); b.disabled = true;
    api("POST", { id: id, device: dev, on: on }).then(function (j) {
      delete busy[k]; state = j; render(); refreshNav();
      toast(titleOf(id) + (on ? " 已固定到" : " 已移出") + (dev === "pc" ? " PC 侧栏" : "手机底栏"));
    }).catch(function (err) { delete busy[k]; render(); toast(err.message); });
  });
  window.wbNavPinsReload = load;   // 插件页启用/停用后由 refreshNav 调用，让开关的置灰状态跟上
  window.wbNavPinsFill = fill;     // 插件卡片重画后调用，把开关放回卡片
  load();
})();
