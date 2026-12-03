/* 工作台 · 首页「编辑首页」弹窗（2026-11-30）
 * 首页顶部卡片区标题旁的「编辑首页」→ 3D 弹窗（WBPop）：列出所有可用卡片（内核、内置插件、我的插件），
 * 每张一个显示开关和 ↑ ↓（手机能点，不靠拖动），底部「恢复默认」。每次改动立即存服务器 /api/home/layout，
 * 关掉弹窗时有改动就重新载入首页（隐藏的卡片不出页、也不去取数据）。
 * 另管：包的小卡 data-hc-every 定时刷新（页面看不见时不刷）；实时更新（2026-12-02）：别处改了数据，已加载的小卡按 data-live 马上重取，
 * 首页布局在别的设备上改了出提示条「刷新首页」。
 * ES5，用 WBC（static/wb-common.js）。
 */
(function () {
  var btn = document.getElementById("hlEdit"), modal = document.getElementById("hlModal");
  if (!btn || !modal || !window.WBC) { return; }
  var list = document.getElementById("hlList"), msg = document.getElementById("hlMsg"),
    resetBtn = document.getElementById("hlReset"), S = null, dirty = false, busy = false, resetArm = 0;
  var esc = WBC.esc;

  function say(m, bad) {
    msg.textContent = m || ""; msg.className = "cd-msg" + (bad ? " bad" : "");
    if (m && !bad) { setTimeout(function () { if (msg.textContent === m) { msg.textContent = ""; } }, 2500); }
  }
  function regionIds(reg) {
    var out = [];
    (S.cards || []).forEach(function (c) { if (c.region === reg) { out.push(c.id); } });
    return out;
  }
  function onCount() { var n = 0; (S.cards || []).forEach(function (c) { if (c.on) { n++; } }); return n; }
  function find(id) { for (var i = 0; i < S.cards.length; i++) { if (S.cards[i].id === id) { return S.cards[i]; } } return null; }

  function render() {
    if (!S) { return; }
    var h = "";
    (S.regions || []).forEach(function (r) {
      var ids = regionIds(r.id);
      if (!ids.length) { return; }
      h += '<div class="hl-sec">' + esc(r.name) + '</div><div class="hl-grp" role="list">';
      ids.forEach(function (id, i) {
        var c = find(id), t = esc(c.title);
        h += '<div class="hl-row' + (c.on ? "" : " off") + '" role="listitem" data-id="' + esc(id) + '">' +
          '<span class="hl-nm"><b>' + t + '</b><small>' + esc(c.src) + (c.kind === "plugin" ? " · 我的插件" : "") + '</small></span>' +
          '<button type="button" class="hl-mv" data-mv="-1" aria-label="上移 ' + t + '"' + (i === 0 ? " disabled" : "") + '>↑</button>' +
          '<button type="button" class="hl-mv" data-mv="1" aria-label="下移 ' + t + '"' + (i === ids.length - 1 ? " disabled" : "") + '>↓</button>' +
          '<button type="button" class="hl-sw" role="switch" aria-checked="' + (c.on ? "true" : "false") + '" aria-label="在首页显示 ' + t + '"><i></i></button>' +
          '</div>';
      });
      h += '</div>';
    });
    list.innerHTML = h || '<div class="meta">没有可用的卡片</div>';
  }

  function send(body, ok) {
    if (busy) { return; }
    busy = true;
    WBC.post("/api/home/layout", body, { soft: 1 }).then(function (d) {
      busy = false;
      if (d && d.ok) { dirty = true; S = d; render(); if (ok) { say(ok); } }
      else { say((d && d.msg) || "没保存上，再点一次", true); render(); }
    });
  }

  list.addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("button") : null;
    if (!b || !S || busy) { return; }
    var row = b.closest(".hl-row"), id = row && row.getAttribute("data-id"), c = id && find(id);
    if (!c) { return; }
    if (b.classList.contains("hl-sw")) {
      if (c.on && onCount() <= 1) { say("至少留一张卡片，首页不能全空", true); return; }
      var v = {}; v[id] = !c.on;
      send({ visible: v }, (c.on ? "已隐藏「" : "已显示「") + c.title + "」");
    } else if (b.hasAttribute("data-mv")) {
      var ids = regionIds(c.region), i = ids.indexOf(id), j = i + parseInt(b.getAttribute("data-mv"), 10);
      if (j < 0 || j >= ids.length) { return; }
      ids[i] = ids[j]; ids[j] = id;
      send({ order: ids });
      setTimeout(function () {   // 重画后焦点留在同一张卡片的同一个按钮上（键盘 / 读屏连续调）
        var r2 = list.querySelector('.hl-row[data-id="' + id.replace(/["\\]/g, "") + '"] [data-mv="' + b.getAttribute("data-mv") + '"]');
        if (r2 && !r2.disabled) { r2.focus(); }
      }, 300);
    }
  });

  resetBtn.addEventListener("click", function () {
    if (!resetArm) {   // 点两次才恢复，免得误碰把排好的顺序弄没
      resetArm = setTimeout(function () { resetArm = 0; resetBtn.textContent = "恢复默认"; resetBtn.classList.remove("arm"); }, 4000);
      resetBtn.textContent = "再点一次确认"; resetBtn.classList.add("arm");
      return;
    }
    clearTimeout(resetArm); resetArm = 0; resetBtn.textContent = "恢复默认"; resetBtn.classList.remove("arm");
    send({ reset: true }, "已恢复默认：全部显示，原来的顺序");
  });

  function load() {
    list.innerHTML = '<div class="meta">加载中…</div>';
    WBC.api("GET", "/api/home/layout", null, { soft: 1 }).then(function (d) {
      if (d && d.ok) { S = d; render(); } else { list.innerHTML = '<div class="meta">读不到首页设置：' + esc((d && d.msg) || "") + '</div>'; }
    });
  }
  function open(e) {
    if (e) { e.stopPropagation(); }
    say(""); dirty = false; load();
    if (window.WBPop) { WBPop.open(modal, modal.firstElementChild, btn); } else { modal.classList.add("open"); }
  }
  function close() {
    if (!modal.classList.contains("open")) { return; }
    if (window.WBPop) { WBPop.close(modal, modal.firstElementChild, btn); } else { modal.classList.remove("open"); }
    if (dirty) { setTimeout(function () { location.reload(); }, 260); }
    try { btn.focus(); } catch (err) {}
  }
  btn.addEventListener("click", open);
  modal.addEventListener("click", function (e) { if (e.target === modal) { close(); } });
  document.getElementById("hlDone").addEventListener("click", close);
  document.getElementById("hlClose").addEventListener("click", close);
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") { close(); } });

  /* 包的小卡：r.home("card", …, every=秒) 定时刷新内容（只换 .widget-b，页面看不见、还没第一次取到时不刷） */
  Array.prototype.forEach.call(document.querySelectorAll("[data-hc-every]"), function (card) {
    var sec = parseInt(card.getAttribute("data-hc-every"), 10), id = card.getAttribute("data-card");
    if (!(sec >= 60) || !id) { return; }
    setInterval(function () {
      var b = card.querySelector(".widget-b");
      if (document.hidden || !b || b.hasAttribute("data-lz") || !document.body.contains(card)) { return; }
      WBC.api("GET", "/api/home/cards?ids=" + encodeURIComponent(id), null, { soft: 1 }).then(function (d) {
        var c = d && d.cards && d.cards[id];
        if (c && c.ok) { b.innerHTML = c.html || ""; try { window.dispatchEvent(new Event("resize")); } catch (err) {} }
      });
    }, sec * 1000);
  });

  /* 实时更新（2026-12-02，WBC.onData，同一批变更已在 WBC 里合并）：
   * 已加载的小卡（包的标准卡片、「Agent 最近做了什么」）一次请求重取；卡片 data-live 声明了显示哪些数据域的，只在这些变了时重取，
   * 没声明的任何变化都重取。只换 .widget-b 里的内容、内容没变不动，不闪。 */
  function touches(live, changes) {
    for (var i = 0; i < changes.length; i++) {
      var t = changes[i].type;
      if (t === "all") { return true; }
      for (var j = 0; j < live.length; j++) {
        var x = live[j];
        if (x === t || (x.charAt(x.length - 1) === "*" && t.indexOf(x.slice(0, -1)) === 0)) { return true; }
      }
    }
    return false;
  }
  function refetch(changes) {
    var ids = [], boxes = {};
    Array.prototype.forEach.call(document.querySelectorAll(".hc-card[data-card]"), function (card) {
      var id = card.getAttribute("data-card"), b = card.querySelector(".widget-b");
      if (!id || !b || b.hasAttribute("data-lz") || boxes[id]) { return; }
      var live = (card.getAttribute("data-live") || "").split(/\s+/).filter(function (x) { return !!x; });
      if (live.length && !touches(live, changes)) { return; }
      boxes[id] = b; ids.push(id);
    });
    for (var k = 0; k < ids.length; k += 8) {   // /api/home/cards 一次最多 8 张
      (function (part) {
        WBC.api("GET", "/api/home/cards?ids=" + encodeURIComponent(part.join(",")), null, { soft: 1 }).then(function (d) {
          var cards = (d && d.cards) || {}, hit = false;
          part.forEach(function (id) {
            var c = cards[id], b = boxes[id];
            if (!c || !c.ok || !document.body.contains(b) || b.getAttribute("data-wbh") === (c.html || "")) { return; }
            b.innerHTML = c.html || ""; b.setAttribute("data-wbh", c.html || ""); hit = true;
          });
          if (hit) { try { window.dispatchEvent(new Event("resize")); } catch (err) {} }
        });
      })(ids.slice(k, k + 8));
    }
  }
  if (WBC.onData) {
    WBC.onData("*", refetch);
    WBC.onData(["home_layout"], function (changes) {
      if (!changes.some(function (c) { return c.type === "home_layout"; })) { return; }   // 只是全量重读（重启）时不提示
      if (modal.classList.contains("open")) { if (!busy) { load(); } return; }
      var head = document.querySelector(".hl-head");
      if (head && head.parentNode) {
        WBC.staleBar(head.parentNode, { key: "hl", text: "首页的卡片布局刚在别的页面或设备上改过。", action: "刷新首页",
          onAction: function () { location.reload(); } });
      }
    });
  }
})();
