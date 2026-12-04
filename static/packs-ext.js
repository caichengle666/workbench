/* 插件页「安装扩展包」（2026-12-04，后端 wbcore/plugins/packs_ext.py）。ES5，用 WBC（esc/escAttr/toast）和 WBPop（3D 弹窗）。
 * 流程：选 zip → POST /api/plugin-admin/ext/stage（原始字节）→ 预览（包、共享文件、文件清单、完整权限警示）
 *      → 勾「我知道这是完整权限的代码」→ POST /api/plugin-admin/ext/install {token, ack:true} → 结果（不用重启 / 要重启）。
 * 关弹窗或取消时 POST /api/plugin-admin/ext/cancel 清掉暂存。装完派发 wb-packs-ext-changed，插件页重读列表、换导航。 */
(function () {
  if (window.WBPacksExt) { return; }
  var W = window.WBC || {};
  var esc = W.esc || function (s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return "&#" + c.charCodeAt(0) + ";"; }); };
  var escAttr = W.escAttr || esc;
  var MAX = 16 * 1024 * 1024;
  var mask = null, box = null, opener = null, token = "", busyNow = false;

  function size(n) {
    n = +n || 0;
    if (n < 1024) { return n + " B"; }
    if (n < 1048576) { return (n / 1024).toFixed(1) + " KB"; }
    return (n / 1048576).toFixed(1) + " MB";
  }
  function postJson(u, body) {
    return fetch(u, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-WB": "1" },
      body: JSON.stringify(body || {}) }).then(function (r) {
      return r.json().catch(function () { return { ok: false, msg: "服务器返回 " + r.status }; });
    }, function () { return { ok: false, msg: "网络断了，稍后再试" }; });
  }
  function postZip(file) {
    return fetch("/api/plugin-admin/ext/stage", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/zip", "X-WB": "1" }, body: file }).then(function (r) {
      return r.json().catch(function () { return { ok: false, msg: r.status === 413 ? "文件太大" : "服务器返回 " + r.status }; });
    }, function () { return { ok: false, msg: "网络断了，稍后再试" }; });
  }

  /* ---------- 弹窗 ---------- */
  function ensure() {
    if (mask) { return; }
    mask = document.createElement("div");
    mask.className = "cd-modal px-modal";
    mask.innerHTML = '<div class="cd-modal-box px-box wb-solid wb-glass" role="dialog" aria-modal="true" aria-labelledby="pxTitle"></div>';
    document.body.appendChild(mask);
    box = mask.firstChild;
    mask.addEventListener("mousedown", function (e) { if (e.target === mask && !busyNow) { close(); } });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && mask.classList.contains("open") && !busyNow) { close(); } });
    box.addEventListener("click", onClick);
    box.addEventListener("change", onChange);
  }
  function show(html) {
    ensure();
    box.innerHTML = html;
    if (!mask.classList.contains("open")) {
      if (window.WBPop) { window.WBPop.open(mask, box, opener); } else { mask.classList.add("open"); }
    }
    box.scrollTop = 0;
  }
  function close() {
    if (!mask) { return; }
    if (token) { postJson("/api/plugin-admin/ext/cancel", { token: token }); token = ""; }
    if (window.WBPop) { window.WBPop.close(mask, box, opener); } else { mask.classList.remove("open"); }
    if (opener && opener.focus) { try { opener.focus(); } catch (e) {} }
  }
  function busy(on) { busyNow = !!on; if (box) { box.classList.toggle("px-busy", !!on); } }

  var TRUST = "扩展包是完整权限的代码：和工作台在同一个进程里运行，能读写工作台的全部数据和密钥、能联网、能执行任何操作。只装你自己或你信任的人打包的扩展包。";

  function pickHtml(msg, problems) {
    return '<div class="px-top"><h3 id="pxTitle">安装扩展包</h3><button type="button" class="px-x" data-px="close" aria-label="关闭">×</button></div>' +
      '<div class="px-sub">扩展包是部署方 / 自己发布的整包功能（比如专用页面、首页卡片），装好后和内置插件一样用。zip 根目录要有 <code>bundle.json</code>，最多 16MB。</div>' +
      '<div class="px-warn" role="note"><b>完整权限</b>' + esc(TRUST) + '</div>' +
      '<label class="px-file"><span>选择扩展包 zip</span><input type="file" id="pxFile" accept=".zip,application/zip"></label>' +
      (msg ? '<div class="px-err" role="alert">' + esc(msg) + (problems && problems.length ? '<ul>' + problems.slice(0, 12).map(function (p) { return "<li>" + esc(p) + "</li>"; }).join("") + "</ul>" : "") + "</div>" : "") +
      '<div class="px-foot"><button type="button" data-px="close">取消</button><button type="button" class="btn" data-px="stage" id="pxStage">上传并检查</button></div>';
  }

  function previewHtml(p) {
    var b = p.bundle || {}, h = [];
    h.push('<div class="px-top"><h3 id="pxTitle">安装扩展包：' + esc(b.title || b.name) + '</h3><button type="button" class="px-x" data-px="close" aria-label="关闭">×</button></div>');
    h.push('<div class="px-sub">' + esc(b.name) + " · 版本 <b>" + esc(b.version) + "</b>" + (p.installed_version ? "（现在装的是 " + esc(p.installed_version) + "）" : "") +
      (b.built_at ? " · 打包于 " + esc(b.built_at.slice(0, 16).replace("T", " ")) : "") + (b.source ? " · " + esc(b.source) : "") + "</div>");
    if (b.desc) { h.push('<p class="px-desc">' + esc(b.desc) + "</p>"); }
    h.push('<div class="px-sec">包含的插件</div><div class="px-packs">');
    (p.packs || []).forEach(function (k) {
      var act = k.action === "upgrade" ? '<span class="px-tag up">升级' + (k.current_version ? " " + esc(k.current_version) + " → " + esc(k.version) : "") + "</span>" : '<span class="px-tag new">新装</span>';
      h.push('<div class="px-pk"><div class="px-pk-h"><b>' + esc(k.name) + '</b><code>' + esc(k.id) + "</code>" + act + "</div>" +
        (k.desc ? '<div class="px-pk-d">' + esc(k.desc) + "</div>" : "") +
        '<div class="px-pk-m">' + k.files + " 个文件 · " + size(k.bytes) + (k.provides && k.provides.length ? " · 提供：" + esc(k.provides.join("、")) : "") + "</div></div>");
    });
    h.push("</div>");
    if ((p.shared || []).length) {
      h.push('<div class="px-sec">共享文件</div><div class="px-shared">' + p.shared.map(function (s) {
        return "<code>" + esc(s.name) + "</code>" + '<span class="px-tag ' + escAttr(s.action) + '">' + ({ "new": "新放", replace: "替换", same: "没变" }[s.action] || "") + "</span>";
      }).join(" ") + "</div>");
    }
    h.push('<details class="px-files"><summary>文件清单（' + p.file_count + " 个，共 " + size(p.total_bytes) + "）</summary><ul>" +
      (p.files || []).map(function (f) { return "<li><code>" + esc(f.path) + "</code><span>" + size(f.size) + "</span></li>"; }).join("") + "</ul></details>");
    (p.warnings || []).forEach(function (w) { h.push('<div class="px-note">' + esc(w) + "</div>"); });
    h.push('<div class="px-note">' + (p.restart_expected ? "装好后<b>要重启服务</b>才生效（这些插件这次运行里已经加载过旧版，重启前继续用旧代码）；旧版放进回收站，可以回退。"
      : "装好后马上就能用，不用重启。插件的启用状态、设置和数据都保留原样。") + "</div>");
    h.push('<div class="px-warn" role="note"><b>完整权限</b>' + esc(p.trust_note || TRUST) + "</div>");
    h.push('<label class="px-ack"><input type="checkbox" id="pxAck"> 我知道这是完整权限的代码，确认安装</label>');
    h.push('<div class="px-foot"><button type="button" data-px="close">取消</button><button type="button" class="btn" data-px="install" id="pxInstall" disabled>' +
      ((p.packs || []).some(function (k) { return k.action === "upgrade"; }) ? "升级" : "安装") + "</button></div>");
    return h.join("");
  }

  function doneHtml(r) {
    return '<div class="px-top"><h3 id="pxTitle">' + (r.restart ? "已安装，重启后生效" : "已安装") + '</h3><button type="button" class="px-x" data-px="close" aria-label="关闭">×</button></div>' +
      '<div class="px-done' + (r.restart ? " px-rs" : "") + '" role="status">' + esc(r.msg || "") + "</div>" +
      (r.restart ? '<div class="px-note">重启服务：容器部署 <code>docker restart &lt;容器名&gt;</code>；裸机 <code>sudo systemctl restart workbench</code>。重启前旧代码照常运行。</div>' : "") +
      '<div class="px-foot"><button type="button" class="btn" data-px="close">完成</button></div>';
  }

  function onChange(e) {
    if (e.target && e.target.id === "pxAck") {
      var b = box.querySelector("#pxInstall");
      if (b) { b.disabled = !e.target.checked; }
    }
  }

  function onClick(e) {
    var b = e.target.closest && e.target.closest("[data-px]");
    if (!b || busyNow) { return; }
    var act = b.getAttribute("data-px");
    if (act === "close") { close(); return; }
    if (act === "stage") {
      var inp = box.querySelector("#pxFile"), f = inp && inp.files && inp.files[0];
      if (!f) { show(pickHtml("请先选择扩展包 zip。")); return; }
      if (!/\.zip$/i.test(f.name)) { show(pickHtml("请选择 .zip 文件。")); return; }
      if (f.size > MAX) { show(pickHtml("扩展包 zip 最大 16MB。")); return; }
      busy(true); b.disabled = true; b.textContent = "检查中…";
      postZip(f).then(function (r) {
        busy(false);
        if (r && r.ok && r.token) { token = r.token; show(previewHtml(r)); }
        else { show(pickHtml((r && r.msg) || "检查没通过", r && r.problems)); }
      });
      return;
    }
    if (act === "install") {
      var ack = box.querySelector("#pxAck");
      if (!ack || !ack.checked) { return; }
      busy(true); b.disabled = true; b.textContent = "安装中…";
      postJson("/api/plugin-admin/ext/install", { token: token, ack: true }).then(function (r) {
        busy(false);
        if (r && r.ok) {
          token = "";
          show(doneHtml(r));
          try { document.dispatchEvent(new CustomEvent("wb-packs-ext-changed", { detail: r })); } catch (x) {}
          if (W.toast) { W.toast(r.restart ? "已安装，重启服务后生效" : "已安装扩展包"); }
        } else {
          if (r && r.code === "gone") { token = ""; show(pickHtml(r.msg)); return; }
          b.disabled = false; b.textContent = "安装";
          var el = box.querySelector(".px-err");
          if (!el) { el = document.createElement("div"); el.className = "px-err"; el.setAttribute("role", "alert"); box.querySelector(".px-foot").parentNode.insertBefore(el, box.querySelector(".px-foot")); }
          el.innerHTML = esc((r && r.msg) || "没装成") + (r && r.problems && r.problems.length ? "<ul>" + r.problems.slice(0, 12).map(function (p) { return "<li>" + esc(p) + "</li>"; }).join("") + "</ul>" : "");
        }
      });
    }
  }

  function open(from) {
    opener = from || null;
    token = "";
    show(pickHtml(""));
  }

  window.WBPacksExt = { open: open, close: close };
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-px-open]");
    if (!b) { return; }
    e.preventDefault();
    open(b);
  });
})();
