/* 工作台 · 「交给 Agent」通用弹窗（平台能力，2026-11-27）
 * 任何页面 / 插件都能用：选 Agent（或群）、写指令、点常用指令模板，发到对应会话（POST /api/handoff）。
 * 样式用全站 3D 弹窗（WBPop，没加载到就直接显示），手机上是底部弹层。纯 ES5。
 *
 * WBHandoff.open({
 *   plugin: "files",                       // 必填：插件 id（第一方包或已启用的页面插件）
 *   objects: [{type, id, name, summary}],  // 附带对象，可空，最多 20 个
 *   title: "交给 Agent",                    // 可选
 *   text: "",                              // 预填指令
 *   templates: [["分析这个表", "请分析…"], …] // 插件自己的常用指令（排在通用模板前面）
 *   from: 被点的元素,                        // 3D 动画从这里弹出
 *   onDone: function (res) {}               // 发出后回调，res = {ok, conv, msg_id, objects, agent_name}
 * })  → 返回 Promise（发出 resolve 结果，取消 resolve null）；没有 Promise 的老浏览器返回 undefined。
 * 页面插件里用 SDK 的 WB.askAgent({...})，插件 id 自动带上。
 */
(function () {
  if (window.WBHandoff) { return; }
  var COMMON = [
    ["总结要点", "请帮我总结要点，列出关键结论和需要我决定的事。"],
    ["检查问题", "请帮我检查有没有错误、遗漏或前后矛盾的地方，逐条列出并给出修改建议。"],
    ["整理成表", "请把内容整理成表格（列出你认为合适的列），发我。"],
    ["写回复", "请根据内容帮我起草一份回复，语气专业、简洁。"],
    ["翻译", "请翻译成英文，保留原有格式。"]
  ];
  var LS = "wb_handoff_agent";
  var el = {}, cur = null, agents = null, groups = [], busy = false, resolveFn = null;

  function esc(s) { return WBC.esc(s); }   // 公共库 static/wb-common.js（页面插件里由 SDK 先加载）
  function $(id) { return document.getElementById(id); }

  function css() {
    if ($("wbh-css")) { return; }
    var st = document.createElement("style");
    st.id = "wbh-css";
    st.textContent =
      ".wbh-mask{position:fixed;inset:0;z-index:9000;display:none;align-items:center;justify-content:center;background:rgba(15,23,42,.45);padding:16px;box-sizing:border-box}" +
      ".wbh-mask.open{display:flex}" +
      ".wbh-box{--wbh-bg:#fff;--wbh-ink:var(--text,#1e293b);--wbh-mute:var(--muted,#64748b);--wbh-line:var(--line,#e2e8f0);--wbh-soft:#f1f5f9;--wbh-acc:#0f766e;" +
      "background:var(--wbh-bg);color:var(--wbh-ink);width:min(520px,100%);max-height:calc(100vh - 32px);display:flex;flex-direction:column;border-radius:16px;box-shadow:0 24px 60px rgba(15,23,42,.35);overflow:hidden;font:14px/1.5 -apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei','Noto Sans CJK SC',sans-serif;box-sizing:border-box}" +
      "[data-theme=dark] .wbh-box{--wbh-bg:#121a2b;--wbh-ink:var(--text,#e2e8f0);--wbh-mute:var(--muted,#94a3b8);--wbh-line:var(--line,#1f2a3e);--wbh-soft:#18223a;--wbh-acc:#0d9488}" +
      "body.has-bg .wbh-box,html.glass .wbh-box{--wbh-soft:rgba(241,245,249,.9)}" +
      "[data-theme=dark] body.has-bg .wbh-box,html.glass[data-theme=dark] .wbh-box{--wbh-soft:rgba(24,34,58,.92)}" +
      ".wbh-box *{box-sizing:border-box}" +
      ".wbh-head{display:flex;align-items:flex-start;gap:10px;padding:16px 18px 10px}" +
      ".wbh-head h3{margin:0;font-size:17px;flex:1;min-width:0}" +
      ".wbh-x{border:0;background:var(--wbh-soft);color:var(--wbh-ink);width:36px;height:36px;border-radius:10px;font-size:20px;line-height:1;cursor:pointer;flex:none}" +
      ".wbh-body{padding:0 18px 12px;overflow:auto;flex:1}" +
      ".wbh-objs{margin:0 0 12px;padding:8px 10px;border-radius:10px;background:var(--wbh-soft);font-size:13px;max-height:120px;overflow:auto}" +
      ".wbh-objs div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.wbh-objs small{color:var(--wbh-mute)}" +
      ".wbh-lbl{display:block;font-size:12px;color:var(--wbh-mute);margin:10px 0 6px}" +
      ".wbh-agents,.wbh-tpls{display:flex;flex-wrap:wrap;gap:8px}" +
      ".wbh-chip{border:1px solid var(--wbh-line);background:transparent;color:var(--wbh-ink);border-radius:999px;padding:7px 14px;min-height:38px;font:inherit;font-size:13px;cursor:pointer;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}" +
      ".wbh-chip.on{border-color:var(--wbh-acc);background:var(--wbh-acc);color:#fff}" +
      ".wbh-chip .off{display:inline-block;width:7px;height:7px;border-radius:50%;background:#94a3b8;margin-right:6px;vertical-align:1px}" +
      ".wbh-chip .live{display:inline-block;width:7px;height:7px;border-radius:50%;background:#22c55e;margin-right:6px;vertical-align:1px}" +
      ".wbh-tpls .wbh-chip{min-height:34px;padding:5px 12px;background:var(--wbh-soft);border-color:transparent}" +
      ".wbh-ta{width:100%;min-height:96px;resize:vertical;border:1px solid var(--wbh-line);border-radius:10px;padding:10px 12px;font:inherit;font-size:16px;background:var(--wbh-soft);color:var(--wbh-ink);outline:none}" +
      ".wbh-ta:focus{border-color:var(--wbh-acc);background:var(--wbh-bg)}" +
      ".wbh-cnt{text-align:right;font-size:12px;color:var(--wbh-mute)}" +
      ".wbh-foot{display:flex;align-items:center;gap:10px;padding:12px 18px;border-top:1px solid var(--wbh-line);padding-bottom:max(12px,env(safe-area-inset-bottom))}" +
      ".wbh-msg{flex:1;min-width:0;font-size:13px;color:var(--wbh-mute)}.wbh-msg.err{color:#dc2626}.wbh-msg.ok{color:var(--wbh-acc)}" +
      ".wbh-btn{border:1px solid var(--wbh-line);background:transparent;color:var(--wbh-ink);border-radius:10px;min-height:42px;padding:0 16px;font:inherit;cursor:pointer;flex:none}" +
      ".wbh-btn.pri{background:var(--wbh-acc);border-color:var(--wbh-acc);color:#fff;font-weight:600}.wbh-btn[disabled]{opacity:.55;cursor:default}" +
      ".wbh-msg a{color:var(--wbh-acc)}" +
      "@media(max-width:600px){.wbh-mask{align-items:flex-end;padding:0}.wbh-box{width:100%;max-height:92vh;border-radius:16px 16px 0 0}}";
    (document.head || document.documentElement).appendChild(st);
  }

  function build() {
    if (el.mask) { return; }
    css();
    var m = document.createElement("div");
    m.className = "wbh-mask";
    m.id = "wbhMask";
    m.setAttribute("aria-hidden", "true");
    m.innerHTML = '<div class="wbh-box wb-solid" id="wbhBox" role="dialog" aria-modal="true" aria-labelledby="wbhTitle">' +
      '<div class="wbh-head"><h3 id="wbhTitle">交给 Agent</h3><button type="button" class="wbh-x" id="wbhClose" aria-label="关闭">×</button></div>' +
      '<div class="wbh-body"><div class="wbh-objs" id="wbhObjs"></div>' +
      '<span class="wbh-lbl" id="wbhAgLbl">交给谁</span><div class="wbh-agents" id="wbhAgents" role="radiogroup" aria-labelledby="wbhAgLbl"><span class="wbh-msg">正在读取 Agent…</span></div>' +
      '<span class="wbh-lbl">常用指令（点一下填进去）</span><div class="wbh-tpls" id="wbhTpls"></div>' +
      '<label class="wbh-lbl" for="wbhText">要它做什么</label><textarea class="wbh-ta" id="wbhText" maxlength="2000" placeholder="比如：分析这个表；把这份合同第 3 条改成…"></textarea>' +
      '<div class="wbh-cnt"><span id="wbhCnt">0</span> / 2000</div></div>' +
      '<div class="wbh-foot"><span class="wbh-msg" id="wbhMsg" role="status" aria-live="polite"></span>' +
      '<button type="button" class="wbh-btn" id="wbhCancel">取消</button><button type="button" class="wbh-btn pri" id="wbhSend">发送</button></div></div>';
    document.body.appendChild(m);
    el = { mask: m, box: $("wbhBox"), objs: $("wbhObjs"), agents: $("wbhAgents"), tpls: $("wbhTpls"), text: $("wbhText"),
      cnt: $("wbhCnt"), msg: $("wbhMsg"), send: $("wbhSend"), title: $("wbhTitle") };
    $("wbhClose").addEventListener("click", function () { close(null); });
    $("wbhCancel").addEventListener("click", function () { close(null); });
    m.addEventListener("click", function (e) { if (e.target === m) { close(null); } });
    document.addEventListener("keydown", function (e) { if ((e.key === "Escape" || e.keyCode === 27) && m.classList.contains("open")) { close(null); } });
    el.text.addEventListener("input", function () { el.cnt.textContent = el.text.value.length; });
    el.send.addEventListener("click", send);
    el.agents.addEventListener("click", function (e) {
      var b = e.target.closest ? e.target.closest("[data-conv]") : null;
      if (!b) { return; }
      pick(b.getAttribute("data-conv"));
    });
    el.tpls.addEventListener("click", function (e) {
      var b = e.target.closest ? e.target.closest("[data-tpl]") : null;
      if (!b || !cur) { return; }
      var t = cur.tpls[+b.getAttribute("data-tpl")];
      if (!t) { return; }
      var v = el.text.value.replace(/\s+$/, "");
      el.text.value = v ? (v + "\n" + t[1]) : t[1];
      el.cnt.textContent = el.text.value.length;
      el.text.focus();
    });
  }

  function say(t, cls, html) {
    el.msg.className = "wbh-msg" + (cls ? " " + cls : "");
    if (html) { el.msg.innerHTML = t; } else { el.msg.textContent = t || ""; }
  }

  function pick(conv) {
    cur.conv = conv;
    var bs = el.agents.querySelectorAll("[data-conv]");
    for (var i = 0; i < bs.length; i++) {
      var on = bs[i].getAttribute("data-conv") === conv;
      bs[i].classList.toggle("on", on);
      bs[i].setAttribute("aria-checked", on ? "true" : "false");
    }
  }

  function renderAgents() {
    var h = "", last = "";
    try { last = localStorage.getItem(LS) || ""; } catch (e) {}
    var all = [];
    (agents || []).forEach(function (a) { all.push({ conv: a.id, name: a.name || a.id, off: a.status === "offline", live: a.status === "live", title: a.statusText || "" }); });
    (groups || []).forEach(function (g) { all.push({ conv: g.id, name: "群 · " + (g.name || g.id), title: "群里按管家规则派活" }); });
    if (!all.length) { el.agents.innerHTML = '<span class="wbh-msg err">还没有可用的 Agent，先在「Agent → 接入」里添加。</span>'; return; }
    all.forEach(function (a) {
      h += '<button type="button" class="wbh-chip" role="radio" aria-checked="false" data-conv="' + esc(a.conv) + '" title="' + esc(a.title) + '">' +
        (a.off ? '<i class="off"></i>' : (a.live ? '<i class="live"></i>' : "")) + esc(a.name) + "</button>";
    });
    el.agents.innerHTML = h;
    var want = cur.agent || last;
    var ok = false;
    all.forEach(function (a) { if (a.conv === want) { ok = true; } });
    pick(ok ? want : all[0].conv);
  }

  function loadAgents() {
    if (agents) { renderAgents(); return; }
    var x = new XMLHttpRequest();
    x.open("GET", "/api/chat/agents");
    x.onload = function () {
      var r = null;
      try { r = JSON.parse(x.responseText); } catch (e) {}
      if (!r || !r.ok) { el.agents.innerHTML = '<span class="wbh-msg err">读不到 Agent 名单（' + x.status + '），稍后再试</span>'; return; }
      agents = r.agents || []; groups = r.groups || [];
      if (cur) { renderAgents(); }
    };
    x.onerror = function () { el.agents.innerHTML = '<span class="wbh-msg err">网络不通，读不到 Agent 名单</span>'; };
    x.send();
  }

  function renderObjs(objs) {
    if (!objs.length) { el.objs.style.display = "none"; return; }
    el.objs.style.display = "";
    var h = "";
    objs.slice(0, 6).forEach(function (o) {
      h += "<div>· " + esc(o.name || o.id) + (o.summary ? " <small>" + esc(o.summary) + "</small>" : "") + "</div>";
    });
    if (objs.length > 6) { h += "<div><small>等共 " + objs.length + " 项</small></div>"; }
    el.objs.innerHTML = h;
  }

  function open(o) {
    o = o || {};
    build();
    if (resolveFn) { var r0 = resolveFn; resolveFn = null; r0(null); }
    var tpls = [];
    (o.templates || []).forEach(function (t) { if (t && t[0] && t[1]) { tpls.push([String(t[0]), String(t[1])]); } });
    COMMON.forEach(function (t) { tpls.push(t); });
    cur = { plugin: String(o.plugin || ""), objects: (o.objects || []).slice(0, 20), tpls: tpls, from: o.from || null,
      onDone: o.onDone, agent: o.agent || "", conv: "" };
    el.title.textContent = o.title || "交给 Agent";
    renderObjs(cur.objects);
    var th = "";
    tpls.forEach(function (t, i) { th += '<button type="button" class="wbh-chip" data-tpl="' + i + '" title="' + esc(t[1]) + '">' + esc(t[0]) + "</button>"; });
    el.tpls.innerHTML = th;
    el.text.value = o.text || "";
    el.cnt.textContent = el.text.value.length;
    say("");
    busy = false;
    el.send.disabled = false;
    el.send.textContent = "发送";
    loadAgents();
    el.mask.setAttribute("aria-hidden", "false");
    cur.focusBack = document.activeElement;
    if (window.WBPop) { window.WBPop.open(el.mask, el.box, cur.from); } else { el.mask.classList.add("open"); }
    setTimeout(function () { try { el.text.focus(); } catch (e) {} }, 80);
    if (typeof Promise === "function") {
      return new Promise(function (res) { resolveFn = res; });
    }
  }

  function close(result) {
    if (!el.mask || !el.mask.classList.contains("open")) { return; }
    el.mask.setAttribute("aria-hidden", "true");
    if (window.WBPop) { window.WBPop.close(el.mask, el.box, cur && cur.from); } else { el.mask.classList.remove("open"); }
    try { if (cur && cur.focusBack && cur.focusBack.focus) { cur.focusBack.focus(); } } catch (e) {}
    if (resolveFn) { var r = resolveFn; resolveFn = null; r(result || null); }
  }

  function send() {
    if (busy || !cur) { return; }
    if (cur.sent) { close(cur.sent); return; }
    var text = el.text.value.replace(/^\s+|\s+$/g, "");
    if (!cur.conv) { say("先选一个 Agent", "err"); return; }
    if (!text) { say("写一句要它做什么，或点上面的常用指令", "err"); el.text.focus(); return; }
    busy = true;
    el.send.disabled = true;
    say("正在发送…");
    var x = new XMLHttpRequest();
    x.open("POST", "/api/handoff");
    x.setRequestHeader("Content-Type", "application/json");
    x.setRequestHeader("X-WB", "1");
    x.onload = function () {
      var r = null;
      try { r = JSON.parse(x.responseText); } catch (e) {}
      busy = false;
      el.send.disabled = false;
      if (!r || !r.ok) { say((r && r.msg) || ("没发出去（" + x.status + "）"), "err"); return; }
      try { localStorage.setItem(LS, cur.conv); } catch (e) {}
      var name = cur.conv;
      (agents || []).concat(groups || []).forEach(function (a) { if (a.id === cur.conv) { name = a.name || a.id; } });
      r.agent_name = name;
      say('已发给 ' + esc(name) + ' · <a href="/?mode=agent&amp;a=' + encodeURIComponent(cur.conv) + '">去会话看看</a>', "ok", true);
      el.send.textContent = "完成";
      cur.sent = r;
      var done = cur.onDone;
      if (typeof done === "function") { try { done(r); } catch (e) {} }
    };
    x.onerror = function () { busy = false; el.send.disabled = false; say("网络不通，没发出去，稍后再点发送", "err"); };
    x.send(JSON.stringify({ plugin: cur.plugin, agent: cur.conv, text: text, objects: cur.objects }));
  }

  window.WBHandoff = { open: open, close: function () { close(null); }, templates: COMMON };
})();
